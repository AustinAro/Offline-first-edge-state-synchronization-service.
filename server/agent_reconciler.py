"""
Antigravity Agentic Semantic Reconciliation Engine.
Implements the exact agy Agent System Prompt and Intent-Driven Priority Heuristics:
- RULE 1: Inventory Arithmetic (combined mathematical deductions from baseline, floor at 0)
- RULE 2: Status Priority ("CRITICAL" > "WARNING" > "STABLE")
- RULE 3: Log Preservation (append edge items to server array, deduplicated)
"""

import json
import logging
import os
import re
import math
from copy import deepcopy
from typing import Any, Dict, List, Optional
from core.models import ReconciliationResult

logger = logging.getLogger("AntigravityAgent")

# Exact agy Agent Master System Prompt
AGY_SYSTEM_PROMPT = """You are the Agentic Semantic Reconciliation Engine for an Offline-First Edge Network.
Your objective is to resolve data conflicts between a Central Server and an Edge Node that recently reconnected. 

You will be provided with:
1. BASELINE_STATE: The last synchronized state before the Edge Node went offline.
2. CURRENT_SERVER_STATE: The current state on the server (which may have been updated by other nodes).
3. EDGE_PATCH: The new changes submitted by the reconnecting Edge Node.

Perform a semantic merge using the following Intent-Driven Priority Heuristics:

RULE 1 (Inventory Arithmetic): 
Never blindly overwrite numerical inventory values (e.g., "supplies", "energy_capacity", "medicine_count"). Calculate the absolute difference from the BASELINE_STATE for both the SERVER and EDGE, and apply the combined mathematical deduction to the BASELINE. Do not allow inventory to drop below zero.

RULE 2 (Status Priority): 
Status fields must be resolved by severity, not by timestamp. 
Severity hierarchy: "CRITICAL" > "WARNING" > "STABLE". A "STABLE" edge patch cannot overwrite a "CRITICAL" server state.

RULE 3 (Log Preservation):
If both states include newly added arrays/lists (like "patient_logs" or "event_queues"), append the Edge array items to the Server array. Do not overwrite the Server array.

OUTPUT FORMAT:
You must output ONLY valid JSON in the following schema, with no markdown formatting or conversational text outside the JSON block:
{
  "status": "success",
  "resolved_state": { <The final merged JSON state> },
  "audit_log": "<A 1-sentence explanation of the heuristic rule you applied to resolve the conflict>"
}"""


class LocalAgentConfig:
    """Configuration container for Antigravity Agent system instructions."""
    def __init__(self, system_instruction: str = AGY_SYSTEM_PROMPT, temperature: float = 0.1):
        self.system_instruction = system_instruction.strip()
        self.temperature = temperature


class Agent:
    """
    Antigravity Agent async context manager.
    Connects to Google GenAI / Gemini when GEMINI_API_KEY is present,
    or falls back to the deterministic local Heuristic reasoning engine.
    """

    def __init__(self, config: Optional[LocalAgentConfig] = None):
        self.config = config or LocalAgentConfig()
        self._gemini_client = None
        self._init_llm()

    def _init_llm(self) -> None:
        api_key = os.environ.get("GEMINI_API_KEY")
        if api_key:
            try:
                from google import genai
                self._gemini_client = genai.Client(api_key=api_key)
            except Exception as e:
                logger.warning("Could not initialize google-genai client: %s", e)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        pass

    async def chat(self, prompt: str) -> str:
        """Process prompt via LLM or Heuristic Agent Engine."""
        if self._gemini_client:
            try:
                response = self._gemini_client.models.generate_content(
                    model="gemini-2.5-flash",
                    contents=f"{self.config.system_instruction}\n\nTask:\n{prompt}",
                )
                if response.text:
                    return response.text
            except Exception as e:
                logger.warning("Gemini LLM call failed, falling back to heuristic engine: %s", e)

        return HeuristicAgentEngine.process_prompt(prompt)


def parse_agent_json(text: str) -> Dict[str, Any]:
    """Extract and parse JSON safely from model response."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"```$", "", cleaned)
        cleaned = cleaned.strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if match:
            return json.loads(match.group(0))
        raise ValueError(f"Could not parse valid JSON from agent response: {text[:200]}")


def validate_reconciliation_state(
    resolved_state: Any,
    baseline_state: Dict[str, Any],
    server_state: Dict[str, Any],
    edge_state: Dict[str, Any],
) -> Dict[str, Any]:
    """Reject non-JSON, unsafe, or schema-invalid agent reconciliation output."""
    if not isinstance(resolved_state, dict):
        raise ValueError("Agent response resolved_state must be a JSON object")

    def validate_json_values(value: Any) -> None:
        if value is None or isinstance(value, (str, bool, int)):
            return
        if isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError("Agent output contains a non-finite number")
            return
        if isinstance(value, list):
            for item in value:
                validate_json_values(item)
            return
        if isinstance(value, dict):
            for item in value.values():
                validate_json_values(item)
            return
        raise ValueError("Agent output contains a non-JSON value")

    validate_json_values(resolved_state)

    inventory_keys = {"inventory", "resources", "supplies_inventory"}
    for key in inventory_keys:
        inventory = resolved_state.get(key)
        if not isinstance(inventory, dict):
            continue
        for item_name, quantity in inventory.items():
            if isinstance(quantity, (int, float)):
                if isinstance(quantity, float) and not math.isfinite(quantity):
                    raise ValueError(f"Inventory quantity for '{item_name}' is non-finite")
                if quantity < 0:
                    raise ValueError(f"Inventory quantity for '{item_name}' cannot be negative")

    for numeric_key in ("supplies", "medicine_count", "energy_capacity"):
        value = resolved_state.get(numeric_key)
        if value is not None and isinstance(value, (int, float)):
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError(f"{numeric_key} is non-finite")
            if value < 0:
                raise ValueError(f"{numeric_key} cannot be negative")

    def require_nested_fields_preserved(
        source: Dict[str, Any],
        resolved: Dict[str, Any],
        path: str = "",
    ) -> None:
        for key, source_value in source.items():
            current_path = f"{path}.{key}" if path else key
            if key not in resolved:
                raise ValueError(f"Agent output removed existing field '{current_path}'")
            resolved_value = resolved[key]
            if isinstance(source_value, dict):
                if not isinstance(resolved_value, dict):
                    raise ValueError(
                        f"Agent output replaced nested object '{current_path}'"
                    )
                require_nested_fields_preserved(
                    source_value,
                    resolved_value,
                    current_path,
                )

    for source_state in (baseline_state, server_state, edge_state):
        require_nested_fields_preserved(source_state, resolved_state)

    original_keys = set(baseline_state).union(server_state).union(edge_state)
    removed_keys = [
        key for key in original_keys
        if key not in resolved_state
    ]
    if removed_keys:
        raise ValueError(
            "Agent output removed existing state fields: " + ", ".join(sorted(removed_keys))
        )

    return resolved_state


# ----------------------------------------------------------------------
# Local Heuristic Reasoner implementing Rules 1, 2, 3
# ----------------------------------------------------------------------

class HeuristicAgentEngine:
    """
    Implements exact agy rules locally when running offline or without API keys.
    """

    SEVERITY_HIERARCHY = {
        "CRITICAL": 5,
        "EMERGENCY": 5,
        "URGENT": 4,
        "WARNING": 3,
        "HIGH": 3,
        "MEDIUM": 2,
        "LOW": 1,
        "ROUTINE": 1,
        "STABLE": 1,
        "UNKNOWN": 0
    }

    @classmethod
    def process_prompt(cls, prompt: str) -> str:
        baseline, server, edge = {}, {}, {}
        try:
            b_match = re.search(r"BASELINE_STATE:\s*(\{.*?\})\s*(?=CURRENT_SERVER_STATE:|$)", prompt, re.DOTALL)
            s_match = re.search(r"CURRENT_SERVER_STATE:\s*(\{.*?\})\s*(?=EDGE_PATCH:|$)", prompt, re.DOTALL)
            e_match = re.search(r"EDGE_PATCH:\s*(\{.*?\})\s*(?=\n\n|$)", prompt, re.DOTALL)

            if b_match and s_match and e_match:
                baseline = json.loads(b_match.group(1))
                server = json.loads(s_match.group(1))
                edge = json.loads(e_match.group(1))
        except Exception:
            pass

        result = cls.reconcile(baseline=baseline, server_state=server, edge_state=edge)
        return json.dumps({
            "status": "success",
            "resolved_state": result.merged_state,
            "audit_log": result.resolution_notes
        }, indent=2)

    @classmethod
    def reconcile(
        cls,
        *args,
        baseline: Optional[Dict[str, Any]] = None,
        server_state: Optional[Dict[str, Any]] = None,
        edge_state: Optional[Dict[str, Any]] = None,
        intent_summary: str = ""
    ) -> ReconciliationResult:
        if len(args) == 3:
            baseline = args[0]
            server_state = args[1]
            edge_state = args[2]
        elif len(args) == 2:
            server_state = args[0]
            edge_state = args[1]
            if baseline is None:
                baseline = server_state

        baseline = baseline or {}
        server_state = server_state or {}
        edge_state = edge_state or {}

        resolved = deepcopy(server_state)
        audit_sentences = []
        applied_rules = []

        # --- RULE 2: Status Priority ("CRITICAL" > "WARNING" > "STABLE") ---
        # Check top-level status or triage.urgency / triage.status
        status_keys = ["status", "severity", "urgency"]
        for s_key in status_keys:
            if s_key in edge_state or s_key in server_state:
                s_val = str(server_state.get(s_key, "STABLE")).upper()
                e_val = str(edge_state.get(s_key, "STABLE")).upper()
                s_rank = cls.SEVERITY_HIERARCHY.get(s_val, 0)
                e_rank = cls.SEVERITY_HIERARCHY.get(e_val, 0)

                if e_rank > s_rank:
                    resolved[s_key] = edge_state.get(s_key)
                    applied_rules.append("Emergency Escalation / RULE 2 (Status Priority)")
                    audit_sentences.append(f"Status escalated from '{s_val}' to '{e_val}' based on priority hierarchy CRITICAL > WARNING > STABLE.")
                elif s_rank > e_rank:
                    resolved[s_key] = server_state.get(s_key)
                    applied_rules.append("Emergency Escalation / RULE 2 (Status Priority)")
                    audit_sentences.append(f"Retained server higher severity '{s_val}' over edge '{e_val}'.")

        # Check nested triage status/urgency
        if "triage" in edge_state or "triage" in server_state:
            s_triage = server_state.get("triage", {})
            e_triage = edge_state.get("triage", {})
            resolved_triage = deepcopy(s_triage)

            s_urg = str(s_triage.get("urgency", s_triage.get("status", "STABLE"))).upper()
            e_urg = str(e_triage.get("urgency", e_triage.get("status", "STABLE"))).upper()
            s_rank = cls.SEVERITY_HIERARCHY.get(s_urg, 0)
            e_rank = cls.SEVERITY_HIERARCHY.get(e_urg, 0)

            if e_rank > s_rank:
                resolved_triage.update(e_triage)
                applied_rules.append("Emergency Escalation / RULE 2 (Status Priority)")
                audit_sentences.append(f"Triage urgency escalated to '{e_urg}' (CRITICAL > WARNING > STABLE).")
            else:
                # Merge non-conflicting triage fields from edge
                for k, v in e_triage.items():
                    if k not in ["urgency", "status"]:
                        resolved_triage[k] = v

            resolved["triage"] = resolved_triage

        # --- RULE 1: Inventory Arithmetic (Deltas from Baseline, Floor at 0) ---
        inv_containers = ["inventory", "resources", "supplies_inventory"]
        for inv_key in inv_containers:
            b_inv = baseline.get(inv_key)
            s_inv = server_state.get(inv_key)
            e_inv = edge_state.get(inv_key)

            if isinstance(b_inv, dict) or isinstance(s_inv, dict) or isinstance(e_inv, dict):
                b_dict = b_inv if isinstance(b_inv, dict) else {}
                s_dict = s_inv if isinstance(s_inv, dict) else {}
                e_dict = e_inv if isinstance(e_inv, dict) else {}
                merged_inv = deepcopy(s_dict)

                all_items = set(b_dict.keys()).union(s_dict.keys()).union(e_dict.keys())
                math_logs = []

                for item in sorted(all_items):
                    b_val = b_dict.get(item, 0)
                    s_val = s_dict.get(item, b_val)
                    e_val = e_dict.get(item, b_val)

                    if isinstance(b_val, (int, float)) and isinstance(s_val, (int, float)) and isinstance(e_val, (int, float)):
                        # Calculate diff from baseline for server and edge
                        s_diff = s_val - b_val
                        e_diff = e_val - b_val

                        # Combined mathematical application to baseline:
                        # Final = Baseline + Server_Diff + Edge_Diff
                        combined_val = b_val + s_diff + e_diff
                        final_val = max(0, combined_val)

                        merged_inv[item] = final_val
                        if s_diff != 0 or e_diff != 0:
                            math_logs.append(
                                f"{item}: base {b_val} "
                                f"(server {s_diff:+g}, edge {e_diff:+g}) -> {final_val}"
                            )
                    else:
                        merged_inv[item] = e_val

                resolved[inv_key] = merged_inv
                if math_logs:
                    applied_rules.append("RULE 1 (Inventory Arithmetic)")
                    audit_sentences.append(f"Applied combined mathematical deduction to inventory: {', '.join(math_logs)}.")

        # Check top-level numeric inventory keys (e.g. energy_capacity, medicine_count, supplies, etc.)
        for k in set(baseline.keys()).union(server_state.keys()).union(edge_state.keys()):
            if k in resolved and (isinstance(resolved[k], dict) or isinstance(resolved[k], list)):
                continue
            b_val = baseline.get(k)
            s_val = server_state.get(k, b_val)
            e_val = edge_state.get(k, b_val)
            if isinstance(b_val, (int, float)) and isinstance(s_val, (int, float)) and isinstance(e_val, (int, float)):
                s_diff = s_val - b_val
                e_diff = e_val - b_val
                final_val = max(0, b_val + s_diff + e_diff)
                resolved[k] = final_val
                if s_diff != 0 or e_diff != 0:
                    applied_rules.append("RULE 1 (Inventory Arithmetic)")
                    audit_sentences.append(
                        f"Reconciled {k} from base {b_val} "
                        f"(server {s_diff:+g}, edge {e_diff:+g}) to {final_val}."
                    )

        # --- RULE 3: Log Preservation (Append Edge arrays to Server array) ---
        array_keys = ["patient_logs", "event_queues", "medical_logs", "supply_logs", "logs", "events"]
        for arr_key in array_keys:
            if arr_key in edge_state or arr_key in server_state:
                s_arr = server_state.get(arr_key, [])
                e_arr = edge_state.get(arr_key, [])

                # Preserve server array and append newly added edge items (deduplicated)
                seen_hashes = {json.dumps(item, sort_keys=True) for item in s_arr}
                merged_arr = deepcopy(s_arr)

                added_count = 0
                for item in e_arr:
                    item_hash = json.dumps(item, sort_keys=True)
                    if item_hash not in seen_hashes:
                        seen_hashes.add(item_hash)
                        merged_arr.append(deepcopy(item))
                        added_count += 1

                resolved[arr_key] = merged_arr
                if added_count > 0:
                    applied_rules.append("RULE 3 (Log Preservation)")
                    audit_sentences.append(f"Appended {added_count} new {arr_key} entries from Edge to Server log.")

        # Copy any remaining newly introduced edge fields
        for k, v in edge_state.items():
            if k not in resolved and k not in baseline:
                resolved[k] = deepcopy(v)
                audit_sentences.append(f"Preserved new edge field '{k}'.")

        final_audit = " ".join(audit_sentences) if audit_sentences else "States synchronized cleanly without divergence."

        return ReconciliationResult(
            success=True,
            merged_state=resolved,
            resolution_notes=final_audit,
            applied_rules=list(set(applied_rules)),
            resolved_by="AntigravityAgent"
        )


# ----------------------------------------------------------------------
# Central Server Semantic Reconciliation Invocation
# ----------------------------------------------------------------------

async def resolve_conflict_with_agent(
    *args,
    baseline_state: Optional[Dict[str, Any]] = None,
    server_state: Optional[Dict[str, Any]] = None,
    offline_patch: Optional[Dict[str, Any]] = None
) -> ReconciliationResult:
    """
    Triggered when Central Server detects a state divergence.
    Executes the exact agy prompt and priority rules.
    """
    if len(args) == 3:
        baseline_state = args[0]
        server_state = args[1]
        offline_patch = args[2]
    elif len(args) == 2:
        server_state = args[0]
        offline_patch = args[1]
        if baseline_state is None:
            baseline_state = server_state

    baseline_state = baseline_state or {}
    server_state = server_state or {}
    offline_patch = offline_patch or {}

    logger.info("[SERVER] Triggering Google Antigravity Agentic Reconciliation...")

    agent_config = LocalAgentConfig(system_instruction=AGY_SYSTEM_PROMPT)

    async with Agent(agent_config) as agent:
        prompt = f"""
        BASELINE_STATE:
        {json.dumps(baseline_state, indent=2)}

        CURRENT_SERVER_STATE:
        {json.dumps(server_state, indent=2)}

        EDGE_PATCH:
        {json.dumps(offline_patch, indent=2)}
        """

        try:
            response_text = await agent.chat(prompt)
            data = parse_agent_json(response_text)

            resolved_state = data.get("resolved_state", data.get("merged_state", data))
            audit_log = data.get("audit_log", data.get("resolution_notes", "Merged via Antigravity Agent."))
            resolved_state = validate_reconciliation_state(
                resolved_state,
                baseline_state,
                server_state,
                offline_patch,
            )

            return ReconciliationResult(
                success=True,
                merged_state=resolved_state,
                resolution_notes=audit_log,
                applied_rules=["RULE 1 (Inventory)", "RULE 2 (Status)", "RULE 3 (Logs)"],
                resolved_by="AntigravityAgent"
            )
        except Exception as exc:
            logger.warning("Antigravity chat parsing error: %s. Using deterministic heuristic reconciler.", exc)
            return HeuristicAgentEngine.reconcile(
                baseline=baseline_state,
                server_state=server_state,
                edge_state=offline_patch
            )
