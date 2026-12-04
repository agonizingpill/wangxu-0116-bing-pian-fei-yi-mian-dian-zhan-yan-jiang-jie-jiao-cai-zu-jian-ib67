"""Expose point-in-time outcome samples and craft-level shrinkage for ranking."""
from hashlib import sha256
import json

from domain import editorial, parse
from runtime.errors import BusinessError


def raw_observations(conn, craft, cutoff):
    """Witnessed, deadline-complete sightings visible for a craft at ``cutoff``.

    Receipt clocks (not occurrence clocks) gate inclusion, matching the frozen
    sample rule. The active editorial revision at the cutoff decides which
    equivalence group each original excerpt belongs to.
    """
    parse.stamp(cutoff)
    rows = conn.execute(
        """SELECT s.id,s.excerpt,p.station,s.first_seen,u.received AS sealed,
                   CASE WHEN u.mark='selected' THEN 1 ELSE 0 END AS label
           FROM sightings s JOIN uses u ON u.sighting=s.id
           JOIN packs p ON p.code=s.pack JOIN stations t ON t.station=p.station
           WHERE t.craft=? AND t.state='finished' AND t.wrap_at<?
             AND s.first_seen<? AND s.received<? AND u.selected<? AND u.received<?
             AND EXISTS(SELECT 1 FROM station_witness w
                         WHERE w.station=t.station AND w.state='finished' AND w.recorded<?)
           ORDER BY s.id""",
        (craft, cutoff, cutoff, cutoff, cutoff, cutoff, cutoff),
    ).fetchall()
    revision = editorial.active_revision(conn, craft, cutoff)
    enriched = []
    for row in rows:
        data = dict(row)
        data["revision"] = revision
        data["grp"] = editorial.group_of(conn, craft, revision, row["excerpt"])
        enriched.append(data)
    return enriched


def station_group_outcomes(conn, craft, cutoff):
    """Collapse observations to one station-group vote; any selection is positive."""
    votes = {}
    for event in raw_observations(conn, craft, cutoff):
        key = (event["station"], event["grp"])
        prior = votes.get(key, 0)
        votes[key] = 1 if prior or event["label"] else 0
    return votes


def observations(conn, craft, cutoff):
    return raw_observations(conn, craft, cutoff)


def scores(conn, craft, cutoff):
    votes = station_group_outcomes(conn, craft, cutoff)
    by_group = {}
    total = selected = 0
    for (_station, group), label in votes.items():
        positive, n = by_group.get(group, (0, 0))
        by_group[group] = (positive + label, n + 1)
        total += 1
        selected += label
    baseline = (selected + 1) / (total + 2)
    probabilities = {key: (good + 4 * baseline) / (count + 4) for key, (good, count) in by_group.items()}
    return baseline, probabilities


def frame(conn,key):
    return parse.lookup(conn.execute("SELECT * FROM frozen_sets WHERE code=?",(key,)),"frozen teaching samples")


def freeze(conn,body,_role):
    key=parse.code(body["code"],"sample set")
    craft=parse.code(body["craft"],"craft")
    cutoff=body["cutoff"]
    rows=observations(conn,craft,cutoff)
    encoded=json.dumps([tuple(item) for item in rows],ensure_ascii=False,separators=(",",":")).encode()
    digest=sha256(encoded).hexdigest()
    conn.execute("INSERT INTO frozen_sets VALUES(?,?,?,?,?)",(key,craft,cutoff,digest,len(rows)))
    conn.executemany("INSERT INTO evidence_rows VALUES(?,?,?,?,?,?,?,?)",
                     [(key,r["id"],r["excerpt"],r["station"],r["first_seen"],r["label"],r["sealed"],r["grp"])
                      for r in rows])
    return summary(conn,{"frame":key},"admin")


def summary(conn,body,_role):
    record=frame(conn,body["frame"])
    # One vote per station-group: any selection in the group makes that vote
    # positive. Raw sighting counts remain available through sample-page.
    votes=conn.execute(
        "SELECT grp,count(*) AS received,sum(vote) AS selected FROM ("
        "  SELECT grp,station,max(label) AS vote FROM evidence_rows WHERE frame=? GROUP BY grp,station"
        ") GROUP BY grp ORDER BY grp", (record["code"],),
    ).fetchall()
    positive=sum(i["selected"] for i in votes)
    total=sum(i["received"] for i in votes)
    return {"frame":record,"groups":votes,"positive":positive,"negative":total-positive}


def page(conn,body,_role):
    record=frame(conn,body["frame"])
    after=body.get("after")
    if after is not None:
        after=parse.code(after,"after sighting")
    limit=parse.integer(body.get("limit",25),"sample page size",1,100)
    rows=conn.execute(
        "SELECT sighting,excerpt,grp,station,shown,label,sealed FROM evidence_rows "
        "WHERE frame=? AND (? IS NULL OR sighting>?) ORDER BY sighting LIMIT ?",
        (record["code"],after,after,limit+1),
    ).fetchall()
    return {"frame":record["code"],"rows":rows[:limit],"after":rows[limit-1]["sighting"] if len(rows)>limit else None}


def compare(conn,body,_role):
    older,newer=frame(conn,body["old"]),frame(conn,body["new"])
    if older["craft"]!=newer["craft"] or older["cutoff"]>newer["cutoff"]:
        raise BusinessError("Sample comparison requires one craft and ascending cutoff")
    changes=conn.execute(
        "SELECT new.sighting,new.label,new.excerpt,new.grp FROM evidence_rows new "
        "LEFT JOIN evidence_rows old ON old.frame=? AND old.sighting=new.sighting "
        "WHERE new.frame=? AND old.sighting IS NULL ORDER BY new.sighting",
        (older["code"],newer["code"]),
    ).fetchall()
    return {"prior":older["code"],"current":newer["code"],"newly_observed":changes,
            "delta_count":len(changes)}


def historical_holdout(conn,body,_role):
    record=frame(conn,body["frame"])
    split=body["split"]
    parse.stamp(split)
    if split>=record["cutoff"]:
        raise BusinessError("Holdout boundary must precede the frozen cutoff",400)
    rows=conn.execute(
        "SELECT excerpt,grp,label,shown,sealed FROM evidence_rows WHERE frame=? ORDER BY shown,sighting",
        (record["code"],),
    ).fetchall()
    learning=[row for row in rows if row["shown"]<split and row["sealed"]<split]
    evaluation=[row for row in rows if row["shown"]>=split]
    prior=(sum(row["label"] for row in learning)+1)/(len(learning)+2)
    tally={}
    for row in learning:
        count,hit=tally.get(row["grp"],(0,0))
        tally[row["grp"]]=(count+1,hit+row["label"])
    predictions=[]
    for row in evaluation:
        count,hit=tally.get(row["grp"],(0,0))
        rate=(hit+4*prior)/(count+4)
        predictions.append({"excerpt":row["excerpt"],"group":row["grp"],"prediction":round(rate,7),
                            "label":row["label"],"shown":row["shown"]})
    errors=[(row["prediction"]-row["label"])**2 for row in predictions]
    brier=round(sum(errors)/len(errors),7) if errors else None
    return {"frame":record["code"],"prior":prior,"split":split,"brier":brier,
            "training_rows":len(learning),"test_rows":len(evaluation),
            "crossing_rows":len(rows)-len(learning)-len(evaluation),"scored":predictions}
