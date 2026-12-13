"""Cutoff-safe campaign evidence retrieval and cached creative analysis."""
from __future__ import annotations

import json
import mimetypes
import os
import sqlite3
import threading
import time
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "dataset"
CACHE = Path(__file__).resolve().parent / "cache"
CACHE.mkdir(parents=True, exist_ok=True)
CREATIVE_CACHE = CACHE / "creative_analysis.json"
CREATIVE_USAGE = CACHE / "creative_usage.json"
DBS = {
    "scopes": "case_scopes.sqlite", "limits": "ad_limits.sqlite", "ads": "ads.sqlite",
    "delivery": "delivery_report.sqlite", "outcomes": "outcome_reports.sqlite",
    "secondary": "secondary_reports.sqlite", "ab": "ab_tests.sqlite",
    "video": "video_segment_metrics.sqlite",
}


def _rows(db: str, table: str, where: str = "1", params: tuple = ()) -> list[dict[str, Any]]:
    path = DATA / DBS[db]
    with sqlite3.connect(path) as con:
        con.row_factory = sqlite3.Row
        return [dict(r) for r in con.execute(f'SELECT * FROM "{table}" WHERE {where}', params)]


def _before(row: dict[str, Any], cutoff: str, fields=("reported_on",)) -> bool:
    return all(not row.get(field) or str(row[field])[:10] <= cutoff[:10] for field in fields)


def get_campaign_brief(campaign_id: str) -> str:
    p = DATA / "campaign_briefs" / f"{campaign_id.replace('/', '')}.md"
    return p.read_text(encoding="utf-8") if p.exists() else ""


def query_scopes_and_limits(case_id: str, as_of: str) -> dict[str, list[dict[str, Any]]]:
    scopes = _rows("scopes", "case_scopes", "case_id=?", (case_id,))
    ids = {x["scope_id"] for x in scopes}
    limits = [x for x in _rows("limits", "ad_limits") if x.get("scope_id") in ids
              and _before(x, as_of, ("effective_on", "reported_on"))]
    return {"scopes": scopes, "ad_limits": limits}


def query_delivery_and_outcomes(case_id: str, as_of: str) -> dict[str, list[dict[str, Any]]]:
    scopes = query_scopes_and_limits(case_id, as_of)["scopes"]
    ids = {s["scope_id"] for s in scopes}
    all_ads = _rows("ads", "ads")
    scoped_delivery = [x for x in _rows("delivery", "delivery_report") if x["scope_id"] in ids and x["delivery_date"][:10] <= as_of[:10]]
    client_ad_ids = {x["ad_id"] for x in scoped_delivery}
    campaigns = {a["campaign_id"] for a in all_ads if a["ad_id"] in client_ad_ids}
    peer_ad_ids = {a["ad_id"] for a in all_ads if a.get("campaign_id") in campaigns and a.get("ad_source") == "peer"}
    # Peer deliveries are useful context only for campaigns explicitly linked in the ad catalog.
    peer_delivery = [x for x in _rows("delivery", "delivery_report") if x["ad_id"] in peer_ad_ids and x["delivery_date"][:10] <= as_of[:10]]
    delivery = scoped_delivery + peer_delivery
    delivery_ids = {x["delivery_id"] for x in delivery}
    outcomes = [x for x in _rows("outcomes", "outcome_reports") if x["delivery_id"] in delivery_ids and _before(x, as_of)]
    ads = all_ads
    return {"deliveries": delivery, "outcomes": outcomes, "ads": ads}


def query_secondary_reports(case_id: str, as_of: str) -> list[dict[str, Any]]:
    deliveries = query_delivery_and_outcomes(case_id, as_of)["deliveries"]
    dids = {x["delivery_id"] for x in deliveries}
    return [x for x in _rows("secondary", "secondary_reports") if x["delivery_id"] in dids and _before(x, as_of)]


def query_ab_tests(case_id: str, as_of: str) -> list[dict[str, Any]]:
    deliveries = query_delivery_and_outcomes(case_id, as_of)["deliveries"]
    dids = {x["delivery_id"] for x in deliveries}
    all_rows = _rows("ab", "ab_tests")
    relevant = [x for x in all_rows if x["delivery_id"] in dids]
    relevant_comparisons = {x["comparison_id"] for x in relevant}
    delivery_dates = {x["delivery_id"]: x["delivery_date"] for x in _rows("delivery", "delivery_report")}
    result=[]
    for comp in relevant_comparisons:
        group=[x for x in all_rows if x["comparison_id"]==comp]
        # Avoid partial-arm comparisons: all assignments and each arm delivery must be available by cutoff.
        if not group or any(not _before(x,as_of) for x in group): continue
        if any(not delivery_dates.get(x["delivery_id"]) or delivery_dates[x["delivery_id"]][:10]>as_of[:10] for x in group): continue
        result.extend(group)
    return result


def query_video_segments(case_id: str, as_of: str) -> list[dict[str, Any]]:
    deliveries = query_delivery_and_outcomes(case_id, as_of)["deliveries"]
    dids = {x["delivery_id"] for x in deliveries}
    return [x for x in _rows("video", "video_segment_metrics") if x["delivery_id"] in dids and _before(x, as_of)]


def get_cached_creative_analysis(media_path: str | None = None) -> dict[str, Any]:
    if not CREATIVE_CACHE.exists():
        return {}
    data = json.loads(CREATIVE_CACHE.read_text(encoding="utf-8"))
    return data if media_path is None else data.get(media_path, {})


def analyze_all_creatives(rpm: int = 10) -> dict[str, Any]:
    """Populate the on-disk analysis cache once for every unique catalog media path."""
    assets = {item.strip().replace("\\","/") for r in _rows("ads", "ads") if r.get("media_path")
              for item in r["media_path"].splitlines() if item.strip()}
    assets.update(p.relative_to(DATA).as_posix() for p in (DATA/"media").rglob("*") if p.is_file())
    assets=sorted(assets)
    cache = get_cached_creative_analysis()
    analyzed = skipped = 0; failed=[]
    for asset in assets:
        if asset in cache:
            skipped += 1
            continue
        result = analyze_creative(asset, rpm=rpm)
        status = result.get("status")
        if status == "analyzed": analyzed += 1
        elif status == "quota_exhausted":
            failed.append(asset)
            break
        elif status == "not_analyzed":
            # Keep absence of credentials out of the durable cache so a later keyed run can analyze it.
            failed.append(asset)
        else:
            failed.append(asset)
    # Report every uncached path, including those not reached after a daily quota stop.
    latest=get_cached_creative_analysis()
    uncached=[x for x in assets if x not in latest]
    return {"unique_assets": len(assets), "newly_analyzed": analyzed, "already_cached": skipped,
            "not_analyzed_or_failed": len(uncached), "uncached_paths": uncached}


def analyze_creative(media_path: str, api_key: str | None = None, rpm: int = 10) -> dict[str, Any]:
    """Inspect a media asset once with Gemini and persist structured output.

    Calls are deliberately serialized and rate-limited. 429s use exponential backoff.
    """
    cache = json.loads(CREATIVE_CACHE.read_text(encoding="utf-8")) if CREATIVE_CACHE.exists() else {}
    if media_path in cache:
        return cache[media_path]
    key = api_key or os.environ.get("GEMINI_API_KEY")
    if not key:
        return {"status": "not_analyzed", "reason": "GEMINI_API_KEY is not set"}
    from google import genai
    from google.genai import types

    full = (DATA / media_path).resolve()
    if DATA.resolve() not in full.parents or not full.is_file():
        return {"status": "unavailable", "reason": "media asset missing or outside dataset"}
    mime = mimetypes.guess_type(full.name)[0] or "application/octet-stream"
    prompt = "Describe observable creative elements only: scenes/objects, opening or timestamp moments if video, on-screen text/copy, offer, CTA, audience cues, and possible testable edit. Return concise JSON. Do not infer performance."
    client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=35000))
    payload = types.Part.from_bytes(data=full.read_bytes(), mime_type=mime)
    models = ["gemini-2.5-flash-lite", "gemini-2.5-flash"]
    last = None
    for model in models:
        if model in _UNAVAILABLE_ANALYSIS_MODELS:
            continue
        for attempt in range(6):
            try:
                with _ANALYZE_LOCK:
                    _throttle(rpm)
                    _record_creative_usage(model)
                    response = client.models.generate_content(model=model, contents=[prompt, payload])
                _record_creative_usage(model,response=response)
                answer = response.text or ""
                try:
                    parsed = json.loads(answer[answer.find("{"):answer.rfind("}")+1])
                except Exception:
                    parsed = {"description": answer}
                cache[media_path] = {"status": "analyzed", "model": model, "analysis": parsed}
                _write_cache(cache)
                return cache[media_path]
            except Exception as exc:
                last = exc
                transient=any(tag in str(exc) for tag in ("429","RESOURCE_EXHAUSTED","503","UNAVAILABLE","504","DEADLINE_EXCEEDED","WinError 10054","WinError 10061","timed out"))
                if any(tag in str(exc).lower() for tag in ("per_day","per day","daily quota","requests per day","rpd")):
                    return {"status":"quota_exhausted","reason":"Gemini daily request quota reached; resume after quota reset"}
                if "404" in str(exc) or "NOT_FOUND" in str(exc):
                    _UNAVAILABLE_ANALYSIS_MODELS.add(model)
                    break
                if not transient:
                    break
                retry_cap=6 if ("429" in str(exc) or "RESOURCE_EXHAUSTED" in str(exc)) else 5 if ("503" in str(exc) or "UNAVAILABLE" in str(exc) or "504" in str(exc)) else 2
                if attempt>=retry_cap-1: break
                time.sleep(min(60, 2 ** attempt))
    return {"status": "error", "reason": str(last)[:300]}


_ANALYZE_LOCK = threading.Lock()
_LAST_ANALYSIS_CALL = 0.0
_UNAVAILABLE_ANALYSIS_MODELS=set()
try:
    _UNAVAILABLE_ANALYSIS_MODELS.update(json.loads((CACHE/"model_status.json").read_text(encoding="utf-8")).get("unavailable",[]))
except (OSError,ValueError):
    pass


def _throttle(rpm: int) -> None:
    global _LAST_ANALYSIS_CALL
    wait = max(0, 60 / max(1, rpm) - (time.monotonic() - _LAST_ANALYSIS_CALL))
    if wait:
        time.sleep(wait)
    _LAST_ANALYSIS_CALL = time.monotonic()


def _write_cache(data: dict[str, Any]) -> None:
    tmp = CREATIVE_CACHE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8", newline="\n")
    tmp.replace(CREATIVE_CACHE)


_USAGE_LOCK=threading.Lock()


def _record_creative_usage(model: str, response=None) -> None:
    """Append aggregate provider usage without storing prompts or credentials."""
    with _USAGE_LOCK:
        try: data=json.loads(CREATIVE_USAGE.read_text(encoding="utf-8"))
        except (OSError,ValueError): data={"provider":"Google","models":{}}
        stats=data["models"].setdefault(model,{"calls":0,"input_tokens":0,"output_tokens":0})
        if response is None:
            stats["calls"]+=1
        else:
            usage=getattr(response,"usage_metadata",None)
            stats["input_tokens"]+=getattr(usage,"prompt_token_count",0) or 0
            stats["output_tokens"]+=getattr(usage,"candidates_token_count",0) or 0
        tmp=CREATIVE_USAGE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data,separators=(",",":")),encoding="utf-8",newline="\n")
        tmp.replace(CREATIVE_USAGE)


def get_case_evidence(request: dict[str, Any]) -> dict[str, Any]:
    case_id, campaign_id, cutoff = request["case_id"], request["campaign_id"], request["as_of"]
    perf = query_delivery_and_outcomes(case_id, cutoff)
    ads = {a["ad_id"]: a for a in perf["ads"]}
    scopes = query_scopes_and_limits(case_id, cutoff)
    campaign_ads = [a for a in perf["ads"] if a.get("campaign_id") == campaign_id]
    peer_scope_ids={d["scope_id"] for d in perf["deliveries"] if d["scope_id"] not in {s["scope_id"] for s in scopes["scopes"]}}
    all_scopes=_rows("scopes","case_scopes")
    evidence={
        "brief": get_campaign_brief(campaign_id), "scopes_and_limits": scopes,
        "deliveries": perf["deliveries"], "outcomes": perf["outcomes"],
        "secondary_reports": query_secondary_reports(case_id, cutoff), "ab_tests": query_ab_tests(case_id, cutoff),
        "video_segments": query_video_segments(case_id, cutoff),
        "ads": campaign_ads,
        "creative_analysis": {a["media_path"]: get_cached_creative_analysis(a.get("media_path")) for a in campaign_ads if a.get("media_path")},
        "peer_scopes": [s for s in all_scopes if s["scope_id"] in peer_scope_ids],
        "request": request,
    }
    evidence["candidate_summary"]=_candidate_summary(request,evidence)
    return evidence


def _candidate_summary(request: dict[str, Any], evidence: dict[str, Any]) -> list[dict[str, Any]]:
    """Aggregate client delivery evidence into cutoff-safe, ranked placement candidates."""
    req=request; cutoff=req["as_of"]
    scopes={s["scope_id"]:s for s in evidence["scopes_and_limits"]["scopes"]}
    limits=evidence["scopes_and_limits"]["ad_limits"]
    ads={a["ad_id"]:a for a in evidence["ads"]}
    deliveries=[d for d in evidence["deliveries"] if d["scope_id"] in scopes]
    outcomes_by={}; secondary_by={}
    for row in evidence["outcomes"]:
        if row.get("event")==req.get("success_event") and row.get("stage")=="outcome":
            outcomes_by.setdefault(row["delivery_id"],[]).append(row)
    for row in evidence["secondary_reports"]:
        if row.get("metric")==req.get("secondary_metric"):
            secondary_by.setdefault(row["delivery_id"],[]).append(row)
    grouped={}
    for d in deliveries: grouped.setdefault((d["scope_id"],d["ad_id"]),[]).append(d)
    table=[]
    for (sid,aid),ds in grouped.items():
        scope=scopes[sid]; spend=sum(float(d.get("spend_usd") or 0) for d in ds)
        outcome_records=[]; secondary_records=[]; missing_outcomes=[]; pending_outcomes=[]; missing_secondary=[]; pending_secondary=[]
        for d in ds:
            matching=outcomes_by.get(d["delivery_id"],[])
            settled_outcomes=[x for x in matching if not x.get("settles_on") or x["settles_on"][:10]<=cutoff[:10]]
            if settled_outcomes:
                # One latest published qualifying snapshot per delivery, never a post-cutoff snapshot.
                outcome_records.append(max(settled_outcomes,key=lambda x:(x.get("reported_on") or "",x.get("report_id") or "")))
            elif matching: pending_outcomes.extend(matching)
            else: missing_outcomes.append(d["delivery_id"])
            sr=secondary_by.get(d["delivery_id"],[])
            settled=[x for x in sr if not x.get("settles_on") or x["settles_on"][:10]<=cutoff[:10]]
            if settled: secondary_records.append(max(settled,key=lambda x:(x.get("reported_on") or "",x.get("report_id") or "")))
            elif sr: pending_secondary.extend(sr)
            else: missing_secondary.append(d["delivery_id"])
        count=sum(int(x.get("count") or 0) for x in outcome_records)
        complete_primary=bool(outcome_records) and not missing_outcomes and not pending_outcomes
        secondary_num=sum(int(x.get("numerator") or 0) for x in secondary_records)
        secondary_den=sum(int(x.get("denominator") or 0) for x in secondary_records)
        secondary_complete=bool(secondary_records) and not missing_secondary and not pending_secondary and secondary_den>0
        sec_value=100*secondary_num/secondary_den if secondary_complete else None
        op=req.get("secondary_operator"); lim=float(req.get("secondary_limit_pct") or 0)
        meets=None if sec_value is None else {"<=":sec_value<=lim,"<":sec_value<lim,">=":sec_value>=lim,">":sec_value>lim}.get(op)
        objective=str(req.get("objective") or "").lower()
        outcome_value=float(req.get("outcome_value_usd") or 0)
        incentive=float(req.get("incentive_cost_usd") or 0)
        value_usd=count*outcome_value
        net_value_usd=count*(outcome_value-incentive)
        if objective=="cost_per_outcome": primary_value=spend/count if count>0 else None
        elif "roas" in objective or "return_on_ad_spend" in objective: primary_value=value_usd/spend if spend>0 else None
        else: primary_value=count
        pair_limits=[x for x in limits if x["scope_id"]==sid and x["ad_id"]==aid]
        caps=[float(scope.get("max_spend_usd") or 0)]+[float(x["max_spend_usd"]) for x in pair_limits if x.get("max_spend_usd") is not None]
        cap=min(caps) if caps else 0.0
        # remaining_capacity is a future fulfillment ceiling, not a comparison target
        # against historical outcomes. Only an exhausted (zero) ceiling blocks spend.
        if any(x.get("remaining_capacity") is not None and int(x["remaining_capacity"])<=0 for x in pair_limits): cap=0.0
        why=[]
        if not scope.get("eligible"): why.append("scope_ineligible")
        if not complete_primary: why.append("primary_outcome_pending" if pending_outcomes else "primary_outcome_incomplete")
        if not secondary_complete: why.append("secondary_not_settled_or_incomplete")
        elif meets is not True: why.append("secondary_limit_violated")
        if cap<=0: why.append("no_spend_capacity")
        if count<=0: why.append("no_confirmed_outcomes")
        ids=[x.get("report_id") for x in outcome_records+secondary_records if x.get("report_id")]
        ids.extend(d["delivery_id"] for d in ds)
        ids.extend(x["limit_id"] for x in pair_limits)
        table.append({"ad_variant_id":aid,"scope_id":sid,"region":scope.get("region"),"audience":scope.get("audience"),
          "eligible":bool(scope.get("eligible")),"scope_cap_usd":scope.get("max_spend_usd"),"ad_cap_usd":cap,
          "delivery_ids":[d["delivery_id"] for d in ds],"spend_usd":round(spend,2),"qualifying_outcomes":count if complete_primary else None,
          "primary_metric":req.get("objective"),"primary_value":round(primary_value,4) if primary_value is not None else None,
          "attributed_value_usd":round(value_usd,2) if outcome_value else None,"net_value_after_incentives_usd":round(net_value_usd,2) if outcome_value else None,
          "roas":round(value_usd/spend,4) if outcome_value and spend>0 else None,
          "primary_status":"confirmed" if complete_primary else ("pending" if pending_outcomes else "unavailable"),"secondary_metric":req.get("secondary_metric"),
          "secondary_numerator":secondary_num if secondary_complete else None,"secondary_denominator":secondary_den if secondary_complete else None,
          "secondary_value_pct":round(sec_value,4) if sec_value is not None else None,"secondary_status":"confirmed" if secondary_complete else ("pending" if pending_secondary else "unavailable"),
          "secondary_operator":op,"secondary_limit_pct":lim,"meets_secondary_limit":meets,"fundable":not why,"exclusion_reasons":why,
          "source_ids":ids,"creative":{"copy":ads.get(aid,{}).get("ad_copy"),"cta":ads.get(aid,{}).get("cta"),"media_path":ads.get(aid,{}).get("media_path")}})
    objective=str(req.get("objective") or "").lower()
    minimizing=objective=="cost_per_outcome"
    maximizing_roas="roas" in objective or "return_on_ad_spend" in objective
    by_scope={}
    for row in table:
        if row["fundable"]: by_scope.setdefault(row["scope_id"],[]).append(row)
    for candidates in by_scope.values():
        candidates.sort(key=lambda x:(x["primary_value"] if minimizing else (-float(x.get("roas") or 0) if maximizing_roas else -x["qualifying_outcomes"]),x["ad_variant_id"]))
        for rank,row in enumerate(candidates,1):
            row["rank_in_scope"]=rank
            row["recommended_for_scope"]=rank==1
    scope_winners=[r for r in table if r.get("recommended_for_scope")]
    if minimizing:
        scope_winners.sort(key=lambda x:(x["primary_value"],x["scope_id"],x["ad_variant_id"]))
    elif maximizing_roas:
        scope_winners.sort(key=lambda x:(-float(x.get("roas") or 0),x["scope_id"],x["ad_variant_id"]))
    else:
        scope_winners.sort(key=lambda x:(-x["qualifying_outcomes"],x["scope_id"],x["ad_variant_id"]))
    remaining=float(req.get("budget_usd") or 0)
    for row in scope_winners:
        allocation=round(max(0,min(float(row["ad_cap_usd"] or 0),remaining)),2)
        row["recommended_allocation_usd"]=allocation
        remaining=round(remaining-allocation,2)
    table.sort(key=lambda x:(not x["fundable"],x.get("rank_in_scope",999),x.get("primary_value") if minimizing and x.get("primary_value") is not None else (-float(x.get("roas") or 0) if maximizing_roas else -float(x.get("qualifying_outcomes") or 0)),x["scope_id"],x["ad_variant_id"]))
    return table


def compact_decision_context(request: dict[str, Any], evidence: dict[str, Any], max_chars: int=9000) -> dict[str, Any]:
    """Build a compact prompt payload; raw SQLite records remain in trace, not the model prompt."""
    keep_request=("case_id","campaign_id","question","as_of","decision_deadline","budget_usd","objective","success_event","outcome_value_usd","incentive_cost_usd","secondary_metric","secondary_operator","secondary_limit_pct")
    scopes=evidence["scopes_and_limits"]["scopes"]
    scope_summary=[{k:s.get(k) for k in ("scope_id","region","country","audience","channel","platform","eligible","max_spend_usd")} for s in scopes]
    candidate_fields=("ad_variant_id","scope_id","region","audience","eligible","scope_cap_usd","ad_cap_usd","delivery_ids","spend_usd","qualifying_outcomes","primary_metric","primary_value","primary_status","attributed_value_usd","net_value_after_incentives_usd","roas","secondary_metric","secondary_numerator","secondary_denominator","secondary_value_pct","secondary_status","secondary_operator","secondary_limit_pct","meets_secondary_limit","fundable","exclusion_reasons","rank_in_scope","recommended_for_scope","recommended_allocation_usd","source_ids")
    candidates=[]
    for row in evidence.get("candidate_summary",[]):
        item={k:row.get(k) for k in candidate_fields if k in row}
        creative=row.get("creative") or {}
        item["creative"]={"copy":(creative.get("copy") or "")[:120],"cta":(creative.get("cta") or "")[:60],"media_path":creative.get("media_path")}
        item["source_ids"]=(item.get("source_ids") or [])[:8]
        candidates.append(item)
    comparisons=[]
    for x in evidence.get("ab_tests",[])[:8]:
        comparisons.append({"comparison_id":x.get("comparison_id"),"arm_id":x.get("arm_id"),"delivery_id":x.get("delivery_id"),
          "assignment_method":(x.get("assignment_method") or "")[:100],"changed_element":(x.get("changed_element") or "")[:180],
          "held_fixed":(x.get("held_fixed") or "")[:140],"reported_on":x.get("reported_on")})
    video=[{k:x.get(k) for k in ("segment_report_id","delivery_id","segment_start_ms","segment_end_ms","playbacks_at_start","playbacks_at_end","cta_clicks","reported_on")} for x in evidence.get("video_segments",[])[:8]]
    creatives={}
    for path,record in list(evidence.get("creative_analysis",{}).items())[:8]:
        analysis=record.get("analysis",{}) if isinstance(record,dict) else {}
        digest=json.dumps(analysis,ensure_ascii=False,separators=(",",":"))[:180]
        creatives[path]={"status":record.get("status") if isinstance(record,dict) else "unknown","summary":digest}
    context={"request":{k:request.get(k) for k in keep_request},"brief":evidence["brief"][:1100],
      "scope_limits":scope_summary,"ranked_candidates":candidates,"completed_comparisons":comparisons,
      "video_segments":video,"creative_analysis":creatives,
      "peer_scope_context":[{k:s.get(k) for k in ("scope_id","country","region","audience","channel","eligible")} for s in evidence.get("peer_scopes",[])[:6]]}
    while len(json.dumps(context,ensure_ascii=False,separators=(",",":")))>max_chars:
        if len(context["ranked_candidates"])>8:
            # Keep every recommended winner, dropping the weakest excluded rows first.
            removable=next((i for i in range(len(context["ranked_candidates"])-1,-1,-1) if not context["ranked_candidates"][i].get("recommended_for_scope")),None)
            if removable is not None: context["ranked_candidates"].pop(removable)
            else: context["ranked_candidates"].pop()
        elif len(context["completed_comparisons"])>2: context["completed_comparisons"].pop()
        elif len(context["creative_analysis"])>2: context["creative_analysis"].pop(next(reversed(context["creative_analysis"])))
        elif len(context["video_segments"])>2: context["video_segments"].pop()
        elif len(context["scope_limits"])>6: context["scope_limits"].pop()
        elif len(context["peer_scope_context"])>2: context["peer_scope_context"].pop()
        elif len(context["ranked_candidates"])>2: context["ranked_candidates"].pop()
        elif len(context["brief"])>300: context["brief"]=context["brief"][:300]
        elif len(context["request"].get("question") or "")>500: context["request"]["question"]=(context["request"]["question"] or "")[:500]
        else: break
    return context


def verify_plan(plan: dict[str, Any], request: dict[str, Any], evidence: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    allocations = plan.get("allocations", [])
    budget = float(request["budget_usd"])
    total = sum(float(a.get("allocation_usd", 0)) for a in allocations)
    unallocated = float(plan.get("unallocated_budget_usd", -1))
    if abs(total + unallocated - budget) > .01 or unallocated < -.01:
        errors.append("budget conservation failed")
    scopes = {s["scope_id"]: s for s in evidence["scopes_and_limits"]["scopes"]}
    limits = evidence["scopes_and_limits"]["ad_limits"]
    spend_by_scope: dict[str, float] = {}
    spend_by_pair: dict[tuple[str, str], float] = {}
    has_prescore="candidate_summary" in evidence
    fundable={(x["scope_id"],x["ad_variant_id"]) for x in evidence.get("candidate_summary",[]) if x.get("fundable") and x.get("recommended_for_scope")}
    funded_ads_by_scope={}
    for a in allocations:
        sid, aid = a.get("scope_id") or (a.get("scope") or {}).get("scope_id"), a.get("ad_variant_id")
        amount = float(a.get("allocation_usd", 0))
        s = scopes.get(sid)
        if not s or not s.get("eligible"):
            errors.append(f"ineligible or unknown scope {sid}")
        if amount <= 0:
            errors.append(f"non-positive allocation for {aid}/{sid}")
        if has_prescore and (sid,aid) not in fundable:
            errors.append(f"candidate is not pre-scored fundable for {aid}/{sid}")
        funded_ads_by_scope.setdefault(sid,set()).add(aid)
        spend_by_scope[sid] = spend_by_scope.get(sid, 0) + amount
        spend_by_pair[(sid, aid)] = spend_by_pair.get((sid, aid), 0) + amount
    for sid, amount in spend_by_scope.items():
        if amount > float(scopes[sid].get("max_spend_usd") or 0) + .01:
            errors.append(f"scope cap exceeded for {sid}")
    for sid,ads_in_scope in funded_ads_by_scope.items():
        if len(ads_in_scope)>1:
            errors.append(f"multiple ad variants funded in one scope {sid}")
    for row in limits:
        pair = (row["scope_id"], row["ad_id"])
        if row.get("max_spend_usd") is not None and spend_by_pair.get(pair, 0) > float(row["max_spend_usd"]) + .01:
            errors.append(f"ad limit exceeded for {pair}")
        if row.get("remaining_capacity") is not None and int(row["remaining_capacity"])<=0 and spend_by_pair.get(pair,0)>0:
            errors.append(f"ad capacity exhausted for {pair}")
    op = request.get("secondary_operator")
    limit = float(request.get("secondary_limit_pct") or 0)
    for m in plan.get("decision_metrics", []):
        sec = m.get("secondary") or {}
        value = sec.get("value")
        if value is None:
            continue
        pass_check = {"<=": value <= limit, "<": value < limit, ">=": value >= limit, ">": value > limit}.get(op)
        if pass_check is None:
            errors.append(f"unsupported secondary operator {op}")
        elif sec.get("meets_limit") is not pass_check:
            errors.append("secondary limit flag inconsistent")
        if m.get("ad_variant_id") and any(a.get("ad_variant_id") == m["ad_variant_id"] and a.get("scope_id") == (m.get("scope") or {}).get("scope_id") for a in allocations) and pass_check is False:
            errors.append("funded placement fails secondary limit")
    return errors

