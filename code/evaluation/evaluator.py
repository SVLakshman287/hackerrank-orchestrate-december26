"""Case-level evidence, reasoning, decision and output-contract evaluator."""
from __future__ import annotations
import argparse,csv,json,sys
from pathlib import Path
CODE=Path(__file__).resolve().parents[1]; ROOT=CODE.parent
sys.path.insert(0,str(CODE))
from tools import get_case_evidence,verify_plan

HEADER=["case_id","allocations_json","unallocated_budget_usd","decision_metrics_json","creative_recommendations_json","comparisons_json","evidence_refs_json","rationale"]

def evaluate(input_csv:Path,output_csv:Path,report_path:Path,limit:int|None=None):
    request_rows=list(csv.DictReader(input_csv.open(encoding="utf-8-sig",newline="")))
    if limit is not None: request_rows=request_rows[:max(0,limit)]
    reqs={r["case_id"]:r for r in request_rows}
    rows=list(csv.DictReader(output_csv.open(encoding="utf-8-sig",newline="")))
    verdicts=[]
    for row in rows:
        cid=row.get("case_id"); req=reqs.get(cid); reasons=[]
        if not req: verdicts.append((cid,"FAIL",["case_id not in input"])); continue
        try:
            if list(row.keys())!=HEADER: reasons.append("CSV header mismatch")
            plan={"allocations":json.loads(row["allocations_json"]),"unallocated_budget_usd":float(row["unallocated_budget_usd"]),
              "decision_metrics":json.loads(row["decision_metrics_json"]),"creative_recommendations":json.loads(row["creative_recommendations_json"]),
              "comparisons":json.loads(row["comparisons_json"]),"evidence_refs":json.loads(row["evidence_refs_json"])}
            for alloc in plan["allocations"]:
                if "scope_id" not in alloc: alloc["scope_id"]=(alloc.get("scope") or {}).get("scope_id")
            for k in ("decision_metrics","creative_recommendations","comparisons","evidence_refs","allocations"):
                if not isinstance(plan[k],list) or any(not isinstance(x,dict) for x in plan[k]): reasons.append(f"{k} not array of objects")
            ev=get_case_evidence(req)
            ids={x.get("report_id") for x in ev["outcomes"]+ev["secondary_reports"]}|{x.get("comparison_id") for x in ev["ab_tests"]}|{x.get("delivery_id") for x in ev["deliveries"]}|{x.get("segment_report_id") for x in ev["video_segments"]}|{x.get("limit_id") for x in ev["scopes_and_limits"]["ad_limits"]}|{x.get("ad_id") for x in ev["ads"]}
            known_ids=ids|{cid}|{s["scope_id"] for s in ev["scopes_and_limits"]["scopes"]}
            for ref in plan["evidence_refs"]:
                if ref.get("source_id") not in known_ids:
                    reasons.append(f"unretrieved evidence ref {ref.get('source_id')}")
            # Every evidence record returned must be available at cutoff; tools do this filtering before agent use.
            if any(x.get("reported_on","")[:10]>req["as_of"] for group in (ev["outcomes"],ev["secondary_reports"],ev["ab_tests"],ev["video_segments"]) for x in group): reasons.append("post-cutoff evidence retrieved")
            reasons.extend(verify_plan(plan,req,ev))
            if len(rows)!=len(reqs): reasons.append(f"row coverage mismatch: {len(rows)} vs {len(reqs)}")
        except Exception as e: reasons.append(f"invalid output: {type(e).__name__}: {e}")
        verdicts.append((cid,"PASS" if not reasons else "FAIL",reasons))
    out=["# Evaluation results","",f"Scored rows evaluated: {len(rows)}",f"Input requests: {len(reqs)}","", "| Case | Verdict | Reason |","|---|---|---|"]
    for cid,status,reasons in verdicts: out.append(f"| {cid} | {status} | {('; '.join(reasons) if reasons else 'Evidence cutoff/scope, reasoning fields, constraints, and schema checks passed.').replace('|','\\|')} |")
    report_path.parent.mkdir(parents=True,exist_ok=True); report_path.write_text("\n".join(out)+"\n",encoding="utf-8",newline="\n")
    print(f"Evaluated {len(rows)} rows: {sum(x[1]=='PASS' for x in verdicts)} PASS, {sum(x[1]=='FAIL' for x in verdicts)} FAIL; report {report_path}")
    return verdicts

def main():
    p=argparse.ArgumentParser(); p.add_argument("--input",default="dataset/marketing_requests.csv"); p.add_argument("--output",default="output.csv"); p.add_argument("--report",default="code/evaluation/evaluation.md"); p.add_argument("--limit",type=int,default=None); a=p.parse_args()
    cv=lambda x:(ROOT/x).resolve() if not Path(x).is_absolute() else Path(x)
    evaluate(cv(a.input),cv(a.output),cv(a.report),a.limit)
if __name__=="__main__": main()
