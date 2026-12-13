"""Run campaign plans and write the challenge output contract."""
from __future__ import annotations
import argparse, csv, json, sys, time, hashlib
from pathlib import Path
from typing import Any
from agent import CampaignAgent, load_dotenv_override
from tools import get_case_evidence, analyze_all_creatives

ROOT=Path(__file__).resolve().parents[1]
CODE=Path(__file__).resolve().parent
HEADER=["case_id","allocations_json","unallocated_budget_usd","decision_metrics_json","creative_recommendations_json","comparisons_json","evidence_refs_json","rationale"]
JSON_FIELDS={"allocations_json":"allocations","decision_metrics_json":"decision_metrics","creative_recommendations_json":"creative_recommendations","comparisons_json":"comparisons","evidence_refs_json":"evidence_refs"}

def _compact(value): return json.dumps(value,ensure_ascii=False,separators=(",",":"))

def write_usage(agent: CampaignAgent, n: int, usage_unknown: int = 0):
    usage=agent.usage
    try:
        creative_usage=json.loads((CODE/"cache"/"creative_usage.json").read_text(encoding="utf-8"))
    except (OSError,ValueError):
        creative_usage={"models":{}}
    for model,stats in creative_usage.get("models",{}).items():
        total=usage["models"].setdefault(model,{"calls":0,"input_tokens":0,"output_tokens":0})
        for key in total: total[key]+=stats.get(key,0)
    usage["calls"]=sum(m["calls"] for m in usage["models"].values())
    usage["input_tokens"]=sum(m["input_tokens"] for m in usage["models"].values())
    usage["output_tokens"]=sum(m["output_tokens"] for m in usage["models"].values())
    estimated=0.0
    prices={"gemini-2.5-flash-lite":(0.10,0.40),"gemini-2.5-flash":(0.30,2.50)}
    lines=["# Full run model usage and estimated cost","",f"Provider: {usage['provider']}","", "| Model | Calls | Input tokens | Output tokens | Estimated cost (USD) |","|---|---:|---:|---:|---:|"]
    for name,m in usage["models"].items():
        ip,op=prices.get(name,(0,0)); cost=(m["input_tokens"]*ip+m["output_tokens"]*op)/1_000_000; estimated+=cost
        lines.append(f"| {name} | {m['calls']} | {m['input_tokens']} | {m['output_tokens']} | {cost:.6f} |")
    total=usage["input_tokens"]+usage["output_tokens"]
    lines += ["",f"Model calls: {usage['calls']}",f"Input tokens: {usage['input_tokens']}",f"Output tokens: {usage['output_tokens']}",f"Total tokens: {total}",f"Average tokens per request: {total/max(1,n):.2f}",f"Estimated total cost (USD): {estimated:.6f}",f"Estimated cost per request (USD): {estimated/max(1,n):.8f}","",f"Requests with unavailable checkpoint usage metadata: {usage_unknown}.", "Estimated costs use the current documented Google Gemini Developer API standard rates for text/image/video: gemini-2.5-flash-lite $0.10/M input and $0.40/M output; gemini-2.5-flash $0.30/M input and $2.50/M output. Free-tier calls are free; these figures are a paid-tier estimate and may change."]
    out=CODE/"evaluation"/"usage_report.md"; out.parent.mkdir(parents=True,exist_ok=True); out.write_text("\n".join(lines)+"\n",encoding="utf-8",newline="\n")

def run(input_path: Path, output_path: Path, workers: int, rpm: int, limit: int | None = None):
    requests=list(csv.DictReader(input_path.open(encoding="utf-8-sig",newline="")))
    if limit is not None: requests=requests[:max(0,limit)]
    request_hashes={r["case_id"]:hashlib.sha256(_compact(r).encode("utf-8")).hexdigest() for r in requests}
    agent=CampaignAgent(rpm=rpm)
    cp=CODE/"cache"/"results_checkpoint.jsonl"; cp.parent.mkdir(parents=True,exist_ok=True)
    done={}
    usage_unknown=0
    if cp.exists():
        for line in cp.read_text(encoding="utf-8").splitlines():
            try:
                item=json.loads(line)
                if item.get("request_hash")==request_hashes.get(item.get("case_id")):
                    done[item["case_id"]]=item
            except Exception: pass
    trace_dir=CODE/"traces"; trace_dir.mkdir(parents=True,exist_ok=True)
    output_path.parent.mkdir(parents=True,exist_ok=True)
    # Append-only checkpoint: already-completed case results are reused as-is.
    results={}
    def add_usage(delta):
        if not delta: return
        agent.usage["calls"] += delta.get("calls",0)
        agent.usage["input_tokens"] += delta.get("input_tokens",0)
        agent.usage["output_tokens"] += delta.get("output_tokens",0)
        for model,stats in delta.get("models",{}).items():
            target=agent.usage["models"].setdefault(model,{"calls":0,"input_tokens":0,"output_tokens":0})
            for k in target: target[k]+=stats.get(k,0)
    for req in requests:
        cid=req["case_id"]
        if cid in done:
            results[cid]=done[cid]["row"]
            if done[cid].get("usage") is None: usage_unknown+=1
            else: add_usage(done[cid]["usage"])
            continue
        start=time.time()
        usage_before=json.loads(json.dumps(agent.usage))
        plan, trace=agent.decide(req)
        output_allocations=[{"ad_variant_id":a.get("ad_variant_id"),"scope":{"scope_id":a.get("scope_id") or (a.get("scope") or {}).get("scope_id")},"allocation_usd":a.get("allocation_usd")} for a in plan["allocations"]]
        row={"case_id":cid,"allocations_json":_compact(output_allocations),"unallocated_budget_usd":str(round(float(plan["unallocated_budget_usd"]),2)),
             "decision_metrics_json":_compact(plan["decision_metrics"]),"creative_recommendations_json":_compact(plan["creative_recommendations"]),
             "comparisons_json":_compact(plan["comparisons"]),"evidence_refs_json":_compact(plan["evidence_refs"]),"rationale":plan["rationale"]}
        results[cid]=row
        trace_doc={"case_id":cid,"request":req,"model":trace["model"],"evidence":trace["evidence"],"plan":plan,"verification_issues":trace["verification_issues"],"elapsed_seconds":round(time.time()-start,3)}
        (trace_dir/f"{cid}.json").write_text(json.dumps(trace_doc,ensure_ascii=False,indent=2)+"\n",encoding="utf-8",newline="\n")
        delta={"calls":agent.usage["calls"]-usage_before["calls"],"input_tokens":agent.usage["input_tokens"]-usage_before["input_tokens"],"output_tokens":agent.usage["output_tokens"]-usage_before["output_tokens"],"models":{}}
        for model,stats in agent.usage["models"].items():
            old=usage_before["models"].get(model,{"calls":0,"input_tokens":0,"output_tokens":0})
            change={k:stats[k]-old.get(k,0) for k in stats}
            if any(change.values()): delta["models"][model]=change
        with cp.open("a",encoding="utf-8",newline="\n") as f: f.write(_compact({"case_id":cid,"request_hash":request_hashes[cid],"row":row,"usage":delta})+"\n")
    with output_path.open("w",encoding="utf-8",newline="") as f:
        w=csv.DictWriter(f,fieldnames=HEADER,lineterminator="\n"); w.writeheader()
        for req in requests: w.writerow(results[req["case_id"]])
    write_usage(agent,len(requests),usage_unknown)
    print(f"Wrote {len(results)} rows to {output_path}; model calls this invocation={agent.usage['calls']}")

def main():
    load_dotenv_override()
    p=argparse.ArgumentParser(); p.add_argument("--input",default="dataset/marketing_requests.csv"); p.add_argument("--output",default="output.csv"); p.add_argument("--workers",type=int,default=1); p.add_argument("--rpm",type=int,default=10)
    p.add_argument("--limit",type=int,default=None,help="process only the first N input requests")
    p.add_argument("--analyze-creatives",action="store_true",help="analyze unique catalog media into code/cache/creative_analysis.json, then exit")
    a=p.parse_args()
    if a.analyze_creatives:
        print(json.dumps(analyze_all_creatives(a.rpm),sort_keys=True)); return
    run((ROOT/a.input).resolve() if not Path(a.input).is_absolute() else Path(a.input), (ROOT/a.output).resolve() if not Path(a.output).is_absolute() else Path(a.output),a.workers,a.rpm,a.limit)
if __name__=="__main__": main()
