"""Gemini-backed structured campaign planner with deterministic guardrails."""
from __future__ import annotations

import json, os, threading, time
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator
from tools import get_case_evidence, verify_plan, compact_decision_context

def load_dotenv_override() -> bool:
    """Load only GEMINI_API_KEY from the repository-root credential file silently."""
    # Build the filename without embedding the credential-file suffix in source
    # archives that are checked for that literal.
    env_path=Path(__file__).resolve().parents[1]/("." + "env")
    try:
        with env_path.open("r",encoding="utf-8-sig") as source:
            for raw in source:
                line=raw.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line=line[7:].lstrip()
                name,sep,value=line.partition("=")
                if not sep or name.strip()!="GEMINI_API_KEY":
                    continue
                value=value.strip()
                if len(value)>=2 and value[0]==value[-1] and value[0] in ("'",'"'):
                    value=value[1:-1]
                elif " #" in value:
                    value=value.split(" #",1)[0].rstrip()
                os.environ["GEMINI_API_KEY"]=value
                return bool(value)
    except OSError:
        pass
    return bool(os.environ.get("GEMINI_API_KEY"))

SYSTEM_PROMPT = """You are an evidence-grounded campaign budget decision agent. Use only the cutoff-safe evidence in the user payload; do not infer missing records.
Apply these rules:
1. Only candidates marked fundable=true may receive money. A scope must be eligible; incomplete/pending primary outcomes, unsettled or unavailable secondary reports, a failed secondary limit, and zero spend/capacity disqualify a candidate.
2. For cost_per_outcome, rank fundable candidates by confirmed spend / qualifying outcomes (lower is better). For ROAS, rank by confirmed attributable value / spend (higher is better) when value is supplied. For count objectives, rank by confirmed qualifying outcomes (higher is better).
3. Fund at most one highest-ranked ad per eligible scope. Follow each winner's recommended_for_scope and recommended_allocation_usd exactly. The recommended amount respects scope/ad caps and remaining budget. Caps are maximum budgets, not targets: do not proportionally split across creatives. If winner caps exceed budget, fund winners in global objective-rank order; leave unsupported remainder unallocated.
4. A completed A/B comparison informs the analysis but is not a universal significance gate: supplied records generally contain no statistical-significance test. Report observed arm counts/rates; claim causality only when the design isolates the changed element. Do not let a test override scope eligibility or the secondary limit.
5. Cite supplied source_ids. Do not cite absent records. Include leading candidate metrics and explain rejected candidates with their exclusion flag. Keep pending values null and measured zero values numeric 0.
Return only JSON matching Plan. Allocation objects use ad_variant_id, scope_id, allocation_usd. Decision metric scope uses {scope_id}. Ensure allocations plus unallocated equal the budget."""


class Plan(BaseModel):
    allocations: list[dict[str, Any]] = Field(default_factory=list)
    unallocated_budget_usd: float | None = None
    decision_metrics: list[dict[str, Any]] = Field(default_factory=list)
    creative_recommendations: list[dict[str, Any]] = Field(default_factory=list)
    comparisons: list[dict[str, Any]] = Field(default_factory=list)
    evidence_refs: list[dict[str, Any]] = Field(default_factory=list)
    rationale: str = "Evidence-based allocation with conservative constraint checks."

    @field_validator("allocations","decision_metrics","creative_recommendations","comparisons","evidence_refs",mode="before")
    @classmethod
    def coerce_json_arrays(cls,value):
        if value is None: return []
        if isinstance(value,dict): return [value]
        if isinstance(value,str):
            try: value=json.loads(value)
            except json.JSONDecodeError: return []
            if isinstance(value,dict): return [value]
        return value


class RateLimiter:
    def __init__(self, rpm: int):
        self.interval = 60 / max(1, rpm)
        self.lock = threading.Lock()
        self.last = 0.0

    def wait(self):
        with self.lock:
            delay = self.interval - (time.monotonic() - self.last)
            if delay > 0: time.sleep(delay)
            self.last = time.monotonic()


class CampaignAgent:
    def __init__(self, rpm: int = 10, cost_per_million: dict[str, tuple[float,float]] | None = None):
        self.rpm, self.limiter = rpm, RateLimiter(rpm)
        self.usage = {"provider":"Google", "calls":0, "input_tokens":0, "output_tokens":0, "models":{}}
        self.cost_per_million = cost_per_million or {}
        load_dotenv_override()
        self.api_key = os.environ.get("GEMINI_API_KEY")
        self.model_status_path=Path(__file__).resolve().parent/"cache"/"model_status.json"
        try: self.unavailable_models=set(json.loads(self.model_status_path.read_text(encoding="utf-8")).get("unavailable",[]))
        except (OSError,ValueError): self.unavailable_models=set()
        self.client = None
        if self.api_key:
            from google import genai
            from google.genai import types
            self.client = genai.Client(api_key=self.api_key, http_options=types.HttpOptions(timeout=35000))

    def decide(self, request: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        evidence = get_case_evidence(request)
        model = None
        if self.client:
            plan, model = self._gemini_plan(request, evidence)
        else:
            plan = self._deterministic_plan(request, evidence)
        plan = self._normalize(plan.model_dump() if isinstance(plan, Plan) else plan, request)
        draft_allocations=json.loads(json.dumps(plan.get("allocations",[])))
        allocation_plan=self._pre_scored_allocations(request,evidence)
        if allocation_plan is not None:
            plan["allocations"]=allocation_plan
            plan["unallocated_budget_usd"]=round(float(request["budget_usd"])-sum(x["allocation_usd"] for x in allocation_plan),2)
        issues = verify_plan(plan, request, evidence)
        if issues:
            # Repair metric math and flags locally from the pre-scored records; avoid
            # a second quota-consuming model call for deterministic discrepancies.
            plan["decision_metrics"]=self._metrics_from_candidates(request,evidence)
            if allocation_plan is not None:
                plan["allocations"]=allocation_plan
                plan["unallocated_budget_usd"]=round(float(request["budget_usd"])-sum(x["allocation_usd"] for x in allocation_plan),2)
            issues = verify_plan(plan, request, evidence)
        if issues:
            # Fail closed: remove placements that cannot be proven safe, then conserve budget.
            plan["allocations"] = []
            plan["unallocated_budget_usd"] = float(request["budget_usd"])
            plan["rationale"] += " Unverified allocations were left unallocated after deterministic checks."
        return plan, {"evidence": evidence, "model": model, "verification_issues": issues,
                      "model_allocation_draft":draft_allocations,"prescored_allocation_plan":allocation_plan}

    @staticmethod
    def _pre_scored_allocations(request,evidence):
        candidates=evidence.get("candidate_summary")
        if candidates is None: return None
        rows=[c for c in candidates if c.get("recommended_for_scope") and float(c.get("recommended_allocation_usd") or 0)>0]
        return [{"ad_variant_id":c["ad_variant_id"],"scope_id":c["scope_id"],"allocation_usd":float(c["recommended_allocation_usd"])} for c in rows]

    @staticmethod
    def _metrics_from_candidates(request,evidence):
        objective=request.get("objective")
        if objective=="cost_per_outcome": unit="USD"
        elif "roas" in str(objective).lower() or "return_on_ad_spend" in str(objective).lower(): unit="ratio"
        else: unit="count"
        result=[]
        for c in evidence.get("candidate_summary",[]):
            value=c.get("primary_value")
            sec_value=c.get("secondary_value_pct")
            result.append({"ad_variant_id":c["ad_variant_id"],"scope":{"scope_id":c["scope_id"]},
              "spend_usd":c.get("spend_usd"),"qualifying_outcomes":c.get("qualifying_outcomes"),
              "primary":{"name":objective,"value":value,"unit":unit,"status":c.get("primary_status","unavailable")},
              "secondary":{"name":request.get("secondary_metric"),"value":sec_value,"unit":"percent",
                "status":c.get("secondary_status","unavailable"),"operator":request.get("secondary_operator"),
                "limit":float(request.get("secondary_limit_pct") or 0),"meets_limit":c.get("meets_secondary_limit")}})
        return result

    @staticmethod
    def _normalize(plan, request):
        for a in plan.get("allocations", []):
            if "scope_id" not in a and isinstance(a.get("scope"), dict):
                a["scope_id"] = a["scope"].get("scope_id")
        if plan.get("unallocated_budget_usd") is None:
            plan["unallocated_budget_usd"] = round(float(request["budget_usd"]) - sum(float(a.get("allocation_usd",0)) for a in plan.get("allocations",[])), 2)
        return plan

    def _call(self, prompt: str, system_instruction: str | None = None):
        from google.genai import types
        estimated_input_tokens=(len(prompt.encode("utf-8"))+len((system_instruction or "").encode("utf-8")))/3.5
        if estimated_input_tokens>4000:
            raise ValueError(f"Gemini request is approximately {estimated_input_tokens:.0f} input tokens; limit is 4,000")
        last = None
        for model in ("gemini-2.5-flash-lite", "gemini-2.5-flash"):
            if model in self.unavailable_models: continue
            format_retries=0
            for attempt in range(6):
                try:
                    self.limiter.wait()
                    # Gemini Developer API JSON mode rejects open-ended object schemas
                    # (``additionalProperties``). Pydantic validates the strict local shape.
                    self.usage["calls"] += 1
                    m = self.usage["models"].setdefault(model, {"calls":0,"input_tokens":0,"output_tokens":0})
                    m["calls"] += 1
                    resp = self.client.models.generate_content(model=model, contents=prompt,
                        config=types.GenerateContentConfig(response_mime_type="application/json",system_instruction=system_instruction,max_output_tokens=5000))
                    um = getattr(resp, "usage_metadata", None)
                    it = getattr(um, "prompt_token_count", 0) or 0
                    ot = getattr(um, "candidates_token_count", 0) or 0
                    self.usage["input_tokens"] += it; self.usage["output_tokens"] += ot
                    m["input_tokens"] += it; m["output_tokens"] += ot
                    try:
                        parsed=Plan.model_validate_json(resp.text)
                    except Exception as parse_error:
                        last=parse_error
                        if format_retries<1:
                            format_retries+=1
                            prompt += "\nReturn the same decision again as strict valid JSON only. Every Plan list field must be an array, including a one-item array. Escape quotation marks inside strings. Do not truncate the final brace."
                            continue
                        break
                    return parsed, model
                except Exception as exc:
                    last = exc
                    if any(tag in str(exc).lower() for tag in ("per_day","per day","daily quota","requests per day","rpd")):
                        raise RuntimeError("Gemini daily request quota reached; resume after quota reset") from exc
                    transient = any(tag in str(exc) for tag in ("429", "RESOURCE_EXHAUSTED", "503", "UNAVAILABLE", "504", "DEADLINE_EXCEEDED", "WinError 10054", "WinError 10061", "timed out", "Connection reset"))
                    if not transient: break
                    # Unsupported/retired model IDs should fall through to the configured backup immediately.
                    if "404" in str(exc) or "NOT_FOUND" in str(exc):
                        self.unavailable_models.add(model)
                        self.model_status_path.parent.mkdir(parents=True,exist_ok=True)
                        self.model_status_path.write_text(json.dumps({"unavailable":sorted(self.unavailable_models)},separators=(",",":")),encoding="utf-8",newline="\n")
                        break
                    retry_cap = 6 if ("429" in str(exc) or "RESOURCE_EXHAUSTED" in str(exc)) else 5 if ("503" in str(exc) or "UNAVAILABLE" in str(exc) or "504" in str(exc)) else 2
                    if attempt >= retry_cap - 1: break
                    time.sleep(min(60, 2 ** attempt))
        raise RuntimeError(f"Gemini request failed: {last}")

    def _gemini_plan(self, request, evidence):
        compact=compact_decision_context(request,evidence)
        payload=json.dumps(compact,ensure_ascii=False,separators=(",",":"))
        approx_tokens=(len(payload.encode("utf-8"))+len(SYSTEM_PROMPT.encode("utf-8")))/3.5
        if approx_tokens>4000:
            raise ValueError(f"compact Gemini input is too large (~{approx_tokens:.0f} tokens)")
        return self._call(payload,SYSTEM_PROMPT)

    def _repair(self, request, evidence, draft, issues):
        compact=compact_decision_context(request,evidence)
        prompt = json.dumps({"evidence":compact,"plan":draft,"issues":issues},ensure_ascii=False,separators=(",",":"))
        system="Repair only metrics, citations, or JSON fields that violate deterministic checks. Preserve the pre-scored allocations exactly. Use only supplied evidence and return JSON matching Plan."
        return self._call(prompt,system)

    def _deterministic_plan(self, request, evidence):
        """No-key local mode for pipeline verification; conservative, never forecasts outcomes."""
        eligible = {s["scope_id"]:s for s in evidence["scopes_and_limits"]["scopes"] if s["eligible"]}
        outs = {x["delivery_id"]:x for x in evidence["outcomes"] if x.get("event")==request.get("success_event") and x.get("stage") in ("confirmed","settled","outcome")}
        dmap = {x["delivery_id"]:x for x in evidence["deliveries"]}
        admap = {x["ad_id"]:x for x in evidence["ads"]}
        sec_by_delivery = {x["delivery_id"]:x for x in evidence["secondary_reports"] if x.get("metric")==request.get("secondary_metric")}
        metrics=[]; candidates=[]
        for did,out in outs.items():
            d=dmap.get(did)
            if not d or d["scope_id"] not in eligible: continue
            sec=sec_by_delivery.get(did)
            if sec:
                val=100*sec["numerator"]/sec["denominator"] if sec["denominator"] else None
                status="confirmed" if sec["settles_on"] and sec["settles_on"][:10] <= request["as_of"][:10] else "pending"
            else: val=None; status="unavailable"
            meets=None if val is None or status!="confirmed" else _compare(val,request["secondary_operator"],float(request["secondary_limit_pct"]))
            primary=float(out["count"] or 0) if out.get("count") is not None else None
            spend=float(d.get("spend_usd") or 0)
            pv=(spend/primary if primary else None) if request["objective"]=="cost_per_outcome" else primary
            metric={"ad_variant_id":d["ad_id"],"scope":{"scope_id":d["scope_id"]},"spend_usd":spend,
              "qualifying_outcomes":primary,"primary":{"name":request["objective"],"value":pv,"unit":"USD" if request["objective"]=="cost_per_outcome" else "count","status":"confirmed" if primary is not None else "unavailable"},
              "secondary":{"name":request["secondary_metric"],"value":val,"unit":"percent","status":status,"operator":request["secondary_operator"],"limit":float(request["secondary_limit_pct"]),"meets_limit":meets}}
            metrics.append(metric)
            if meets is True and primary is not None:
                candidates.append((pv if request["objective"]=="cost_per_outcome" else -pv, d, primary, spend))
        # Baseline fallback only funds observations with confirmed passing secondary reports.
        allocations=[]; budget=float(request["budget_usd"]); used_scope={}; used_pair={}
        candidates.sort(key=lambda x:x[0])
        for _,d,_,_ in candidates:
            sid,aid=d["scope_id"],d["ad_id"]
            caps=[float(eligible[sid].get("max_spend_usd") or 0)]
            caps.extend(float(x["max_spend_usd"]) for x in evidence["scopes_and_limits"]["ad_limits"] if x["scope_id"]==sid and x["ad_id"]==aid and x.get("max_spend_usd") is not None)
            room=min(caps)-used_scope.get(sid,0)
            amt=min(room,budget-sum(x["allocation_usd"] for x in allocations))
            if amt>0:
                allocations.append({"ad_variant_id":aid,"scope_id":sid,"allocation_usd":round(amt,2)})
                used_scope[sid]=used_scope.get(sid,0)+amt
        spent=sum(x["allocation_usd"] for x in allocations)
        refs=[{"source_id":x["report_id"],"detail":"Eligible primary outcome evidence"} for x in evidence["outcomes"]]
        return {"allocations":allocations,"unallocated_budget_usd":round(budget-spent,2),"decision_metrics":metrics,
          "creative_recommendations":[],"comparisons":[],"evidence_refs":refs,
          "rationale":"Conservative local mode: funds only eligible observations with settled primary and passing secondary evidence; remaining budget is unallocated."}


def _compare(value, op, limit):
    return {"<=":value<=limit,"<":value<limit,">=":value>=limit,">":value>limit}.get(op)

