"""
Antigravity Agentic Semantic Reconciliation Engine.
Conflict behavior is driven by a validated deployment policy.
"""

import json
import logging
import os
import re
import math
from dataclasses import dataclass
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List, Optional
from core.models import ReconciliationResult

logger = logging.getLogger("AntigravityAgent")

# Exact agy Agent Master System Prompt
AGY_SYSTEM_PROMPT = """You reconcile concurrent JSON state updates for an offline-first system.
Follow only the reconciliation policy supplied in the task. Do not invent field meanings,
severity orderings, arithmetic semantics, or merge rules. Preserve fields not covered by
the policy and explain each policy rule applied. Return only JSON with status, resolved_state,
and audit_log fields."""


@dataclass(frozen=True)
class ReconciliationPolicy:
    inventory_paths: tuple[str, ...] = ()
    numeric_paths: tuple[str, ...] = ()
    severity_paths: tuple[str, ...] = ()
    severity_order: tuple[str, ...] = ()
    append_paths: tuple[str, ...] = ()
    floor_inventory_at_zero: bool = False
    merge_nested_non_policy_fields: bool = False

    @classmethod
    def load(cls, path: Optional[str] = None) -> "ReconciliationPolicy":
        policy_path = path or os.environ.get(
            "SYNC_RECONCILIATION_POLICY_FILE",
            str(Path(__file__).resolve().parents[1] / "config" / "reconciliation-policy.json"),
        )
        if not policy_path:
            if os.environ.get("ENVIRONMENT", "development").lower() == "production":
                raise ValueError("SYNC_RECONCILIATION_POLICY_FILE is required in production.")
            return cls()
        try:
            with open(policy_path, "r", encoding="utf-8") as policy_file:
                data = json.load(policy_file)
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("Reconciliation policy file is not readable valid JSON.") from exc
        if not isinstance(data, dict):
            raise ValueError("Reconciliation policy must be a JSON object.")
        expected = {
            "inventory_paths",
            "numeric_paths",
            "severity_paths",
            "severity_order",
            "append_paths",
            "floor_inventory_at_zero",
            "merge_nested_non_policy_fields",
        }
        if set(data) - expected:
            raise ValueError("Reconciliation policy contains unsupported properties.")
        defaults = cls()
        path_values = {}
        for field_name in (
            "inventory_paths",
            "numeric_paths",
            "severity_paths",
            "severity_order",
            "append_paths",
        ):
            value = data.get(field_name, getattr(defaults, field_name))
            if (
                not isinstance(value, list)
                or any(not isinstance(item, str) or not item.strip() for item in value)
                or len(value) != len(set(value))
            ):
                raise ValueError(f"{field_name} must be a unique list of non-empty strings.")
            path_values[field_name] = tuple(value)
        severity_order = path_values["severity_order"]
        if not severity_order:
            raise ValueError("severity_order must contain at least one value.")
        for bool_field in ("floor_inventory_at_zero", "merge_nested_non_policy_fields"):
            if bool_field in data and not isinstance(data[bool_field], bool):
                raise ValueError(f"{bool_field} must be boolean.")
        return cls(
            **path_values,
            floor_inventory_at_zero=data.get("floor_inventory_at_zero", False),
            merge_nested_non_policy_fields=data.get(
                "merge_nested_non_policy_fields",
                False,
            ),
        )

    def as_dict(self) -> Dict[str, Any]:
        return {
            "inventory_paths": list(self.inventory_paths),
            "numeric_paths": list(self.numeric_paths),
            "severity_paths": list(self.severity_paths),
            "severity_order": list(self.severity_order),
            "append_paths": list(self.append_paths),
            "floor_inventory_at_zero": self.floor_inventory_at_zero,
            "merge_nested_non_policy_fields": self.merge_nested_non_policy_fields,
        }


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
        deterministic_only = os.environ.get(
            "SYNC_DETERMINISTIC_RECONCILIATION",
            "",
        ).strip().lower() in {"1", "true", "yes"}
        if deterministic_only:
            logger.info("External reconciliation disabled by deployment policy.")
            return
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
    policy: Optional[ReconciliationPolicy] = None,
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

    policy = policy or ReconciliationPolicy.load()

    def path_value(state: Dict[str, Any], path: str):
        cursor: Any = state
        for part in path.split("."):
            if not isinstance(cursor, dict) or part not in cursor:
                return None
            cursor = cursor[part]
        return cursor

    if policy.floor_inventory_at_zero:
        for path in policy.inventory_paths:
            inventory = path_value(resolved_state, path)
            if not isinstance(inventory, dict):
                continue
            for item_name, quantity in inventory.items():
                if isinstance(quantity, (int, float)) and not isinstance(quantity, bool):
                    if not math.isfinite(quantity):
                        raise ValueError(f"Inventory quantity for '{item_name}' is non-finite")
                    if quantity < 0:
                        raise ValueError(f"Inventory quantity for '{item_name}' cannot be negative")

        for path in policy.numeric_paths:
            value = path_value(resolved_state, path)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if not math.isfinite(value):
                    raise ValueError(f"{path} is non-finite")
                if value < 0:
                    raise ValueError(f"{path} cannot be negative")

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
        intent_summary: str = "",
        policy: Optional[ReconciliationPolicy] = None,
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
        policy = policy or ReconciliationPolicy.load()

        resolved = deepcopy(server_state)
        audit_sentences = []
        applied_rules = []
        severity_rank = {
            value.upper(): rank
            for rank, value in enumerate(policy.severity_order)
        }

        def path_value(state: Dict[str, Any], path: str):
            cursor: Any = state
            for part in path.split("."):
                if not isinstance(cursor, dict) or part not in cursor:
                    return None
                cursor = cursor[part]
            return cursor

        def set_path(state: Dict[str, Any], path: str, value: Any) -> None:
            parts = path.split(".")
            cursor = state
            for part in parts[:-1]:
                if part not in cursor or not isinstance(cursor[part], dict):
                    cursor[part] = {}
                cursor = cursor[part]
            cursor[parts[-1]] = deepcopy(value)

        for path in policy.severity_paths:
            server_value = path_value(server_state, path)
            edge_value = path_value(edge_state, path)
            if server_value is None or edge_value is None:
                continue
            server_rank = severity_rank.get(str(server_value).upper())
            edge_rank = severity_rank.get(str(edge_value).upper())
            if server_rank is None or edge_rank is None or server_rank == edge_rank:
                continue
            if edge_rank > server_rank:
                set_path(resolved, path, edge_value)
                audit_sentences.append(
                    f"Policy retained the edge's higher-priority '{edge_value}' value at {path}."
                )
            else:
                set_path(resolved, path, server_value)
                audit_sentences.append(
                    f"Policy retained the server's higher-priority '{server_value}' value at {path}."
                )
            applied_rules.append("configured severity priority")

        for path in policy.inventory_paths:
            baseline_value = path_value(baseline, path)
            server_value = path_value(server_state, path)
            edge_value = path_value(edge_state, path)
            if not any(isinstance(value, dict) for value in (
                baseline_value, server_value, edge_value
            )):
                continue
            b_map = baseline_value if isinstance(baseline_value, dict) else {}
            s_map = server_value if isinstance(server_value, dict) else {}
            e_map = edge_value if isinstance(edge_value, dict) else {}
            merged = deepcopy(s_map)
            for item in set(b_map) | set(s_map) | set(e_map):
                b_value = b_map.get(item, 0)
                s_value = s_map.get(item, b_value)
                e_value = e_map.get(item, b_value)
                if all(
                    isinstance(value, (int, float)) and not isinstance(value, bool)
                    for value in (b_value, s_value, e_value)
                ):
                    result = b_value + (s_value - b_value) + (e_value - b_value)
                    merged[item] = max(0, result) if policy.floor_inventory_at_zero else result
                elif item in e_map:
                    merged[item] = deepcopy(e_value)
            set_path(resolved, path, merged)
            applied_rules.append("configured numeric-map merge")

        for path in policy.numeric_paths:
            b_value = path_value(baseline, path)
            s_value = path_value(server_state, path)
            e_value = path_value(edge_state, path)
            if not all(
                isinstance(value, (int, float)) and not isinstance(value, bool)
                for value in (b_value, s_value, e_value)
            ):
                continue
            result = b_value + (s_value - b_value) + (e_value - b_value)
            set_path(
                resolved,
                path,
                max(0, result) if policy.floor_inventory_at_zero else result,
            )
            applied_rules.append("configured numeric delta merge")

        for path in policy.append_paths:
            server_value = path_value(server_state, path)
            edge_value = path_value(edge_state, path)
            if not isinstance(server_value, list) and not isinstance(edge_value, list):
                continue
            server_items = server_value if isinstance(server_value, list) else []
            edge_items = edge_value if isinstance(edge_value, list) else []
            seen = {
                json.dumps(item, sort_keys=True, separators=(",", ":"), allow_nan=False)
                for item in server_items
            }
            merged = deepcopy(server_items)
            appended = 0
            for item in edge_items:
                encoded = json.dumps(
                    item,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )
                if encoded not in seen:
                    seen.add(encoded)
                    merged.append(deepcopy(item))
                    appended += 1
            set_path(resolved, path, merged)
            if appended:
                applied_rules.append("configured append-union")
                audit_sentences.append(
                    f"Preserved {appended} previously unseen entries at {path}."
                )

        if policy.merge_nested_non_policy_fields:
            for path in policy.severity_paths:
                if "." not in path:
                    continue
                parent_path = ".".join(path.split(".")[:-1])
                server_parent = path_value(server_state, parent_path)
                edge_parent = path_value(edge_state, parent_path)
                if not isinstance(edge_parent, dict):
                    continue
                resolved_parent = path_value(resolved, parent_path)
                if not isinstance(resolved_parent, dict):
                    resolved_parent = server_parent if isinstance(server_parent, dict) else {}
                merged_parent = deepcopy(resolved_parent)
                for key, value in edge_parent.items():
                    if f"{parent_path}.{key}" not in policy.severity_paths:
                        merged_parent[key] = deepcopy(value)
                set_path(resolved, parent_path, merged_parent)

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
    offline_patch: Optional[Dict[str, Any]] = None,
    policy: Optional[ReconciliationPolicy] = None,
) -> ReconciliationResult:
    """
    Triggered when Central Server detects a state divergence.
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
    policy = policy or ReconciliationPolicy.load()

    if os.environ.get(
        "SYNC_RECONCILIATION_MODE",
        "deterministic",
    ).lower() == "deterministic":
        return HeuristicAgentEngine.reconcile(
            baseline=baseline_state,
            server_state=server_state,
            edge_state=offline_patch,
            policy=policy,
        )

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

        RECONCILIATION_POLICY:
        {json.dumps(policy.as_dict(), indent=2)}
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
                policy,
            )

            return ReconciliationResult(
                success=True,
                merged_state=resolved_state,
                resolution_notes=audit_log,
                applied_rules=data.get("applied_rules", []),
                resolved_by="AntigravityAgent"
            )
        except Exception as exc:
            logger.warning("Antigravity chat parsing error: %s. Using deterministic heuristic reconciler.", exc)
            return HeuristicAgentEngine.reconcile(
                baseline=baseline_state,
                server_state=server_state,
                edge_state=offline_patch,
                policy=policy,
            )
