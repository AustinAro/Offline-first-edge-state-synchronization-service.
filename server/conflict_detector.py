"""
State Conflict Detector.
Inspects incoming sync payloads against authoritative server records to detect
version divergence, concurrent mutations, and conflicting field paths.
"""

from typing import Any, Dict, List, Optional
from core.models import ConflictReport, SyncPayload


class ConflictDetector:
    """
    Evaluates whether an incoming edge patch can be applied cleanly
    or whether state divergence has occurred.
    """

    @classmethod
    def evaluate(
        cls,
        payload: SyncPayload,
        server_record: Optional[Dict[str, Any]]
    ) -> ConflictReport:
        """
        Check if the payload's baseline version matches the server's current version.
        If not, a conflict event is triggered.
        """
        if server_record is None:
            # First time entity is seen on server, no conflict
            return ConflictReport(
                conflict_detected=False,
                entity_id=payload.entity_id,
                server_version=0,
                edge_baseline_version=payload.baseline_version,
                server_state={},
                edge_state=payload.delta.state_snapshot,
                conflicting_fields=[]
            )

        server_version = server_record["version"]
        server_state = server_record["state"]
        edge_baseline = payload.baseline_version
        edge_state = payload.delta.state_snapshot

        # Clean case: Edge is modifying the latest known server version
        if edge_baseline == server_version:
            return ConflictReport(
                conflict_detected=False,
                entity_id=payload.entity_id,
                server_version=server_version,
                edge_baseline_version=edge_baseline,
                server_state=server_state,
                edge_state=edge_state,
                conflicting_fields=[]
            )

        # Conflict case: Server advanced ahead while edge was disconnected!
        conflicting_fields = cls._find_divergent_fields(
            server_state=server_state,
            edge_state=edge_state,
            operations=payload.delta.operations
        )

        return ConflictReport(
            conflict_detected=True,
            entity_id=payload.entity_id,
            server_version=server_version,
            edge_baseline_version=edge_baseline,
            server_state=server_state,
            edge_state=edge_state,
            conflicting_fields=conflicting_fields
        )

    @classmethod
    def _find_divergent_fields(
        cls,
        server_state: Dict[str, Any],
        edge_state: Dict[str, Any],
        operations: List[Any]
    ) -> List[str]:
        divergent = []
        for op in operations:
            path = op.path
            parts = path.split(".")
            server_cursor = server_state
            edge_cursor = edge_state
            server_exists = True
            edge_exists = True
            for part in parts:
                if isinstance(server_cursor, dict) and part in server_cursor:
                    server_cursor = server_cursor[part]
                else:
                    server_exists = False
                    break
            for part in parts:
                if isinstance(edge_cursor, dict) and part in edge_cursor:
                    edge_cursor = edge_cursor[part]
                else:
                    edge_exists = False
                    break

            if op.op == "remove":
                if server_exists:
                    divergent.append(path)
            elif server_exists and edge_exists and server_cursor != edge_cursor:
                divergent.append(path)
            elif server_exists != edge_exists:
                divergent.append(path)

        if not divergent:
            # Fallback to general top-level key comparison
            all_keys = set(server_state.keys()).union(edge_state.keys())
            for k in all_keys:
                if server_state.get(k) != edge_state.get(k):
                    divergent.append(k)

        return sorted(list(set(divergent)))
