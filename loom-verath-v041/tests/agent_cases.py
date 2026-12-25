"""One worked example for every offline agent: inputs, files and pinned answers.

``expect`` holds answers worked out by hand. ``break_it`` damages a correct
output in a way the agent's own check must catch.
"""

from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass(frozen=True)
class Case:
    entry_id: str
    capability: str
    inputs: dict[str, Any] = field(default_factory=dict)
    files: dict[str, str] = field(default_factory=dict)
    expect: dict[str, Any] = field(default_factory=dict)  # output keys to match exactly
    found: list[tuple[str, str]] | None = None  # (rule, record) pairs, all of them
    break_it: Callable[[dict[str, Any]], None] | None = None


def drop_first(output):
    output["findings"].pop(0)


def put(key, value):
    def change(output):
        output[key] = value

    return change


CASES = [
    Case("goetia.01.bael", "privacy.scan", files={"n.txt": "Call +1 555 010 9999\nmail jo@example.com on 2026-01-31\n"},
         expect={"found": [
             {"file": "n.txt", "line": 1, "start": 5, "end": 20, "kind": "phone_or_long_number"},
             {"file": "n.txt", "line": 2, "start": 26, "end": 40, "kind": "email"}]},
         break_it=lambda o: o["found"].pop()),
    Case("goetia.01.bael", "privacy.redact:draft", files={"n.txt": "Card 4111 1111 1111 1111, host 10.1.2.3, password=hunter22\n"},
         expect={"drafts": {"n.txt": "Card [REDACTED:card_number], host [REDACTED:ip_address], password=[REDACTED:credential]\n"}},
         break_it=lambda o: o["drafts"].update({"n.txt": "Card 4111 1111 1111 1111"})),
    Case("goetia.03.vassago", "provenance.trace", {"term": "loom", "include_ledger": True},
         {"a.md": "2025-05-02 The Loom began\nnothing\n", "b.md": "loom, 2024-11-09\n"},
         expect={"earliest_dated": {"date": "2024-11-09", "file": "b.md", "line": 1}},
         break_it=lambda o: o["sources"][0].update(line=2)),
    Case("goetia.05.marbas", "convert.format", files={"d.json": '[{"a": 1.50, "b": "x,y"}, {"a": null, "b": true}]'},
         expect={"content": 'a,b\n1.50,"x,y"\n,true\n', "format": "csv", "records": 2},
         break_it=put("content", "a,b\n1.51,\"x,y\"\n,true\n")),
    Case("goetia.17.botis", "claim.verify", {"quotation": "the work  is done"}, {"r.txt": "We say\nthe work\nis done.", "s.txt": "no"},
         expect={"found": True, "sources_searched": 2}, break_it=put("found", False)),
    Case("goetia.32.asmoday", "math.verify", files={"m.csv": "id,expression,claimed\na,1/3+1/6,0.5\nb,-2^2,4\nc,1/0,0\nd,2^3^2,512\n"},
         expect={"results": [{"id": "a", "status": "correct", "value": "1/2"}, {"id": "b", "status": "incorrect", "value": "-4"},
                             {"id": "c", "status": "not_computable", "value": None}, {"id": "d", "status": "correct", "value": "512"}]},
         break_it=lambda o: o["results"][1].update(status="correct")),
    Case("goetia.58.amy", "access.review", break_it=lambda o: o["certificates"][0].update(agent_id="someone.else")),
    Case("goetia.72.andromalius", "evidence.package", files={"e.txt": "abc"},
         expect={"files": [{"name": "e.txt", "size": 3, "sha256": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"}]},
         break_it=lambda o: o["files"][0].update(size=4)),
    Case("goetia.04.samigina", "records.checklist", files={"need.csv": "id,title\n1,Deed\n2,Permit\n", "have.csv": "id\n2\n3\n"},
         found=[("missing_record", "1"), ("unexpected_record", "3")], expect={"required": 2, "matched": 1}, break_it=drop_first),
    Case("goetia.06.valefor", "audit.loss", files={"s.csv": "id,item,expected,counted,unit_value\n1,Drill,5,3,19.99\n2,Saw,1,2,\n3,Vice,4,3,\n"},
         found=[("shortage", "1"), ("shortage", "3"), ("surplus", "2")],
         expect={"value_short": "39.98", "units_short": 3, "units_over": 1, "shortages_without_value": 1}, break_it=put("value_short", "0")),
    Case("goetia.08.barbatos", "assets.sweep:read",
         files={"t.csv": "id,date,payee,amount\n1,2026-01-01,Host,9.50\n2,2026-02-01,Host,9.5\n3,2026-02-02,Host,8\n4,2026-02-03,Host,-8\n"},
         found=[("repeated_charge", "2")], expect={"repeated_total": "9.5"}, break_it=drop_first),
    Case("goetia.10.buer", "logic.review", {"premises": ["rain -> wet", "wet"], "conclusion": "rain"},
         expect={"valid": False, "counterexample": {"rain": False, "wet": True}, "premises_can_all_be_true": True},
         break_it=lambda o: o.update(valid=True, counterexample=None)),
    Case("goetia.14.leraje", "neglect.rank", {"as_of": "2026-03-01"},
         {"q.csv": "id,opened,priority\na,2026-02-19,1\nb,2026-01-01,5\nc,2026-02-27,1\n"},
         expect={"ranking": [{"id": "b", "age_days": 59, "score": 59}, {"id": "a", "age_days": 10, "score": 50},
                             {"id": "c", "age_days": 2, "score": 10}]},
         break_it=lambda o: o["ranking"].reverse()),
    Case("goetia.20.purson", "asset.verify",
         files={"assets.csv": "id,name,value\na,Van,900\nb,Rig,50\n", "proof.csv": "id,asset_id,value\np,a,800\nq,z,\n"},
         found=[("record_without_asset", "q"), ("unsupported_asset", "b"), ("value_differs", "p")],
         expect={"assets": 2, "supported": 1}, break_it=drop_first),
    Case("goetia.28.berith", "materials.economics",
         {"material_cost": 80, "other_cost": 20, "units_started": 10, "units_good": 8, "unit_price": 25},
         expect={"margin": {"exact": "1/2", "rounded": "0.5"}, "yield": {"exact": "4/5", "rounded": "0.8"},
                 "cost_per_good_unit": {"exact": "25/2", "rounded": "12.5"}},
         break_it=lambda o: o["margin"].update(exact="3/5", rounded="0.6")),
    Case("goetia.33.gaap", "automation.recover", {"older_than_minutes": 0}, expect={"changes_made": 0},
         break_it=lambda o: o["stuck"].append({"session_id": "x"})),
    Case("goetia.34.furfur", "source.grade", files={"s.csv": "id,named_author,dated,primary_source,corroborated,contradicted\n"
                                                             "a,true,true,true,true,false\nb,true,true,true,true,true\nc,false,true,false,false,false\n"},
         expect={"grades": [
             {"id": "a", "score": 4, "grade": "A", "reasons": ["named_author", "dated", "primary_source", "corroborated"]},
             {"id": "b", "score": 2, "grade": "C", "reasons": ["named_author", "dated", "primary_source", "corroborated", "contradicted"]},
             {"id": "c", "score": 1, "grade": "D", "reasons": ["dated"]}]},
         break_it=lambda o: o["grades"][2].update(grade="A")),
    Case("goetia.39.malphas", "plan.schedule", files={"p.csv": "id,duration,depends_on\na,3,\nb,2,a\nc,0.5,a\nd,1,b;c\n"},
         expect={"total_duration": "6", "tasks": {
             "a": {"earliest_start": "0", "latest_start": "0", "slack": "0", "critical": True},
             "b": {"earliest_start": "3", "latest_start": "3", "slack": "0", "critical": True},
             "c": {"earliest_start": "3", "latest_start": "4.5", "slack": "1.5", "critical": False},
             "d": {"earliest_start": "5", "latest_start": "5", "slack": "0", "critical": True}}},
         break_it=lambda o: o["tasks"]["c"].update(slack="0", critical=True)),
    Case("goetia.44.shax", "accessibility.audit", files={
        "i.html": "<html>\n<title>Hi</title>\n<h1>A</h1><h3>B</h3>\n<img src=x>\n<input id=q>\n<label for=r>R</label><input id=r>\n<img id=r alt=''>\n"},
         expect={"issues": [{"file": "i.html", "line": n, "issue": i} for n, i in (
             (1, "missing_language"), (3, "skipped_heading_level"), (4, "missing_alt_text"), (5, "missing_label"), (7, "duplicate_id"))]},
         break_it=lambda o: o["issues"].pop()),
    Case("goetia.46.bifrons", "geometry.compute", {"points": [[0, 0], [4, 0], [4, 3], [2, 1], [0, 3]]},
         expect={"area": {"exact": "8", "rounded": "8"}, "perimeter": "15.656854", "corners": 5},
         break_it=lambda o: o["area"].update(exact="12", rounded="12")),
    Case("goetia.64.haures", "integrity.check", {"manifest": "m.json"}, {
        "a.txt": "abc", "b.txt": "new",
        "m.json": '{"files": [{"name": "a.txt", "sha256": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"},'
                  '{"name": "b.txt", "sha256": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"},'
                  '{"name": "c.txt", "sha256": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"}]}'},
         expect={"files": {"a.txt": "unchanged", "b.txt": "changed", "c.txt": "not_supplied"}, "all_unchanged": False},
         break_it=lambda o: o["files"].update({"b.txt": "unchanged"})),
    Case("goetia.65.andrealphus", "measurement.convert", {"value": 212, "from_unit": "F", "to_unit": "C"},
         expect={"result": {"exact": "100", "rounded": "100"}}, break_it=put("result", {"exact": "101", "rounded": "101"})),
    Case("goetia.66.cimejes", "argument.map",
         files={"c.csv": "id,text,supported_by,evidence\na,Main,b;c,\nb,Loop,d,\nc,Fact,,photo\nd,Loop,b,\ne,Bare,,\nf,Lost,zz,\n"},
         found=[("circular_support", "b"), ("circular_support", "d"), ("unknown_support", "f"), ("unsupported_claim", "e")], break_it=drop_first),
    Case("goetia.70.seere", "custody.verify", files={
        "l.csv": "id,item,holder,received_at,released_at\n1,Disk,Ana,2026-01-01T09:00,2026-01-02T09:00\n2,Disk,Bo,2026-01-02T10:00,2026-01-04T09:00\n"
                 "3,Disk,Cy,2026-01-03T09:00,\n4,Key,Di,2026-01-03T09:00,2026-01-02T09:00\n"},
         found=[("custody_gap", "2"), ("custody_overlap", "3"), ("released_before_received", "4")],
         expect={"current_holders": {"Disk": "Cy", "Key": None}}, break_it=drop_first),
    Case("goetia.12.sitri", "consent.check", {"as_of": "2026-03-01"}, {
        "p.csv": "id,minor,contact_refused,consent_recorded,consent_expires\na,false,true,true,\nb,false,false,false,\nc,false,false,true,2026-02-28\nd,false,false,true,2026-03-01\n"},
         found=[("consent_expired", "c"), ("consent_missing", "b"), ("contact_refused", "a")], expect={"no_flags": ["d"]},
         break_it=lambda o: o["no_flags"].append("a")),
    Case("goetia.16.zepar", "health.information", {"topics": ["tests"]}, break_it=put("statement", "You are fine.")),
    Case("goetia.23.aim", "fire.audit", {"as_of": "2026-03-01"}, {
        "f.csv": "id,item,present,last_checked,interval_days\n1,Alarm,true,2026-01-01,30\n2,Hose,false,,30\n3,Door,true,,30\n4,Exit,true,2026-02-20,30\n5,Lamp,true,2026-04-01,30\n"},
         found=[("check_overdue", "1"), ("date_in_future", "5"), ("missing_item", "2"), ("never_checked", "3")], break_it=drop_first),
    Case("goetia.25.glasya", "safety.plan:draft", {"trusted_contacts": ["A friend"]}, break_it=put("first", "Handle it yourself.")),
    Case("goetia.38.halphas", "stock.readiness", {"target_days": 14}, {
        "s.csv": "id,item,category,stock,daily_use\n1,Rice,food,30,2.5\n2,Water,water,100,5\n3,Tent,shelter,2,0\n"},
         found=[("below_target", "1")], expect={"full_days_of_supply": {"1": 12, "2": 20, "3": None}}, break_it=drop_first),
    Case("goetia.40.raum", "asset.records", files={"o.csv": "id,asset,owner\n1,Boat,Ana\n2,Boat,Bo\n3,Van,Ana\n4,Van,Ana\n"},
         found=[("conflicting_owner", "1"), ("conflicting_owner", "2")], break_it=drop_first),
    Case("goetia.41.focalor", "route.checklist", {"as_of": "2026-03-01"}, {
        "r.csv": "id,item,required,present,expires\n1,Flares,true,true,2026-02-01\n2,Radio,true,false,\n3,Chart,false,false,\n"},
         found=[("expired", "1"), ("missing_required", "2")], break_it=drop_first),
    Case("goetia.42.vepar", "shipping.checklist", {"as_of": "2026-03-01"}, {
        "r.csv": "id,document,required,present,expires\n1,Permit,true,true,2026-02-01\n2,Manifest,true,false,\n"},
         found=[("expired_document", "1"), ("missing_document", "2")], break_it=drop_first),
    Case("goetia.43.sabnock", "inspection.review", {"as_of": "2026-03-01"}, {
        "i.csv": "id,item,result,last_inspected,interval_days\n1,Wall,fail,2026-02-20,90\n2,Gate,pass,2025-01-01,90\n3,Roof,pass,,90\n"},
         found=[("failed_inspection", "1"), ("inspection_overdue", "2"), ("never_inspected", "3")], break_it=drop_first),
    Case("goetia.54.murmur", "citation.check", {"quotes_file": "q.csv"}, {
        "q.csv": 'id,quote,source\n1,"to be",h.txt\n2,"to fly",h.txt\n3,"x",gone.txt\n', "h.txt": "To be?\nor to\nbe."},
         found=[("quotation_not_found", "2"), ("source_not_supplied", "3")], expect={"found_at_line": {"1": 2}}, break_it=drop_first),
    Case("goetia.56.gremory", "asset.search", {"query": "RING"}, {"i.csv": "id,item,location\n1,Gold ring,Drawer\n2,Watch,Safe\n"},
         found=[("match", "1")], break_it=drop_first),
    Case("goetia.63.andras", "conflict.timeline", files={"t.csv": "id,date,text,source\nb,2026-02-01,They left,Ana\na,2026-01-01,We spoke,Bo\n"},
         expect={"timeline": [{"id": "a", "date": "2026-01-01", "text": "We spoke", "source": "Bo"},
                              {"id": "b", "date": "2026-02-01", "text": "They left", "source": "Ana"}]},
         break_it=lambda o: o["timeline"][0].update(text="We argued")),
    Case("goetia.71.dantalion", "simulation.label", files={"s.csv": "id,title,labelled,uses_likeness,consent_ref\n1,Demo,false,true,\n2,Clip,true,true,C-9\n"},
         found=[("missing_label", "1"), ("missing_likeness_consent", "1")], break_it=drop_first),
    Case("goetia.18.bathin", "travel.plan", files={
        "t.csv": "id,start,end,origin,destination,cost\n1,2026-05-01T08:00,2026-05-01T12:00,Lyon,Rome,120.10\n2,2026-05-01T11:00,2026-05-01T13:00,Rome,Bari,30\n"
                 "3,2026-05-02T09:00,2026-05-02T10:00,Pisa,Nice,40\n"},
         found=[("location_gap", "3"), ("overlap", "2")], expect={"total_cost": "190.1"}, break_it=put("total_cost", "150.1")),
    Case("goetia.36.stolas", "observation.review", files={"o.csv": "id,date,location,observer,description\n1,2026-01-01,,Ana,Owl\n2,,Hill,Bo,\n"},
         found=[("missing_date", "2"), ("missing_description", "2"), ("missing_location", "1")], break_it=drop_first),
    Case("goetia.45.vine", "portfolio.rollup", files={"p.csv": "id,project,status,depends_on\n1,A,done,\n2,A,todo,3\n3,B,doing,\n4,B,blocked,9\n"},
         found=[("cross_project_dependency", "2"), ("unknown_dependency", "4"), ("waiting_on_dependency", "2")],
         expect={"projects": {"A": {"todo": 1, "doing": 0, "blocked": 0, "done": 1}, "B": {"todo": 0, "doing": 1, "blocked": 1, "done": 0}}},
         break_it=drop_first),
    Case("goetia.48.haagenti", "notebook.review", files={"n.csv": "id,step,claims_change,before,after\n1,Heat,true,5,5.0\n2,Cool,true,5,\n3,Wait,false,,\n"},
         found=[("no_measured_difference", "1"), ("unmeasured_change", "2")], break_it=drop_first),
    Case("goetia.49.crocell", "flow.compute", {"diameter_m": 2, "velocity_m_s": 1, "volume_m3": 10},
         expect={"area_m2": "3.14159265359", "fill_time_s": "3.18309886184"}, break_it=put("fill_time_s", "3")),
    Case("goetia.51.balam", "exposure.audit", {"as_of": "2026-03-01"}, {
        "d.csv": "id,dataset,sensitivity,audience,kept_since,retention_days\n1,Pay,restricted,internal,2026-01-01,365\n2,Logs,public,public,2025-01-01,30\n"},
         found=[("kept_too_long", "2"), ("shared_too_widely", "1")], break_it=drop_first),
    Case("goetia.52.alloces", "progress.summarize", files={"l.csv": "id,learner,date,minutes,score\n1,Kim,2026-01-01,30,80\n2,Kim,2026-01-08,45.5,85\n3,Kim,2026-01-09,10,\n"},
         expect={"learners": {"Kim": {"sessions": 3, "minutes": "85.5", "scored_sessions": 2, "average_score": "82.5",
                                      "first": "2026-01-01", "last": "2026-01-09"}}},
         break_it=lambda o: o["learners"]["Kim"].update(average_score="90")),
    Case("goetia.59.orias", "dossier.review", files={"d.csv": "id,claim,evidence,evidence_source\n1,Led team,,\n2,Won,letter,Self\n3,Built,photo,Registry\n"},
         found=[("claim_without_evidence", "1"), ("self_attested", "2")], break_it=drop_first),
    Case("goetia.61.zagan", "substitution.compare", files={
        "o.csv": "id,option,category,unit_cost,quantity,meets_requirements\n1,Steel,materials,2.5,10,true\n2,Tin,materials,1,10,false\n3,Alloy,materials,5,5,true\n"},
         found=[("fails_requirements", "2")],
         expect={"total_cost": {"1": "25", "2": "10", "3": "25"}, "lowest_cost_that_fits": {"materials": ["1", "3"]}},
         break_it=lambda o: o["lowest_cost_that_fits"].update(materials=["2"])),
    Case("goetia.62.valac", "inventory.review", files={"i.csv": "id,item,ownership_proof,location\n1,Vase,,Hall\n2,Coin,Receipt,\n"},
         found=[("missing_location", "2"), ("no_ownership_proof", "1")], break_it=drop_first),
    Case("goetia.67.amdusias", "cue.review", {"max_level_db": 85}, {
        "c.csv": "id,start,end,level_db,uses_sample,licence_ref\n1,0,10.5,80,false,\n2,9,12,85.5,true,\n3,12,13,85,true,L-1\n"},
         found=[("overlap", "2"), ("too_loud", "2"), ("unlicensed_sample", "2")], break_it=drop_first),
    Case("goetia.68.belial", "governance.review", files={"g.csv": "id,role,conflict_declared,reason\n1,Chair,true,Skill\n2,Clerk,,\n3,Audit,false,Skill\n"},
         found=[("conflict_declaration_missing", "2"), ("declared_conflict", "1"), ("reason_missing", "2")], break_it=drop_first),
    Case("goetia.69.decarabia", "catalogue.review", files={"c.csv": "id,name,category,reference\n1,Agate,stone,R1\n2, agate ,stone,\n3,,bird,R3\n"},
         found=[("duplicate_name", "1"), ("duplicate_name", "2"), ("missing_name", "3"), ("missing_reference", "2")], break_it=drop_first),
]
