"""
Core data models for Agentic Edge State Synchronizer.
Defines schemas for entity state, delta patches, sync requests/responses,
conflict detection records, and agentic reconciliation results.
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple, Union
from pydantic import BaseModel, ConfigDict, Field
from pydantic import model_validator
import uuid


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted in ISO 8601."""
    return datetime.now(timezone.utc).isoformat()


class CrdtDot(BaseModel):
    """Globally unique operation identity within a CRDT replication group."""

    model_config = ConfigDict(frozen=True)

    replica_id: str = Field(min_length=1)
    counter: int = Field(gt=0)


class ReplicatedListElement(BaseModel):
    """Immutable RGA-style list insertion anchored after another element."""

    model_config = ConfigDict(frozen=True)

    dot: CrdtDot
    after: Optional[CrdtDot] = None
    value: Any


class ReplicatedListState(BaseModel):
    """Ordered-list elements and permanent deletion tombstones."""

    model_config = ConfigDict(frozen=True)

    elements: Tuple[ReplicatedListElement, ...] = ()
    deleted: Tuple[CrdtDot, ...] = ()

    @model_validator(mode="after")
    def validate_unique_dots(self):
        element_dots = [
            (element.dot.replica_id, element.dot.counter)
            for element in self.elements
        ]
        if len(element_dots) != len(set(element_dots)):
            raise ValueError("Replicated list element dots must be unique")

        deleted_dots = [
            (dot.replica_id, dot.counter)
            for dot in self.deleted
        ]
        if len(deleted_dots) != len(set(deleted_dots)):
            raise ValueError("Replicated list tombstones must be unique")
        return self


class MultiValueRegisterEntry(BaseModel):
    """One causally identified value in a multi-value register."""

    model_config = ConfigDict(frozen=True)

    dot: CrdtDot
    value: Any


class MultiValueRegisterState(BaseModel):
    """Register values plus the causal version vector that observed them."""

    model_config = ConfigDict(frozen=True)

    context: Tuple[Tuple[str, int], ...] = ()
    values: Tuple[MultiValueRegisterEntry, ...] = ()

    @model_validator(mode="after")
    def validate_context_and_values(self):
        vector: Dict[str, int] = {}
        for replica_id, counter in self.context:
            if not replica_id or counter <= 0 or replica_id in vector:
                raise ValueError("Register context must contain unique positive counters")
            vector[replica_id] = counter

        value_dots = []
        for entry in self.values:
            dot_key = (entry.dot.replica_id, entry.dot.counter)
            value_dots.append(dot_key)
            if vector.get(entry.dot.replica_id, 0) < entry.dot.counter:
                raise ValueError("Register context must observe every live value")

        if len(value_dots) != len(set(value_dots)):
            raise ValueError("Register value dots must be unique")
        return self


class QueueItemStatus(str, Enum):
    PENDING = "PENDING"
    IN_FLIGHT = "IN_FLIGHT"
    SYNCED = "SYNCED"
    FAILED = "FAILED"
    DEAD_LETTER = "DEAD_LETTER"


class ConflictResolutionStrategy(str, Enum):
    AGENTIC = "AGENTIC"
    LAST_WRITE_WINS = "LAST_WRITE_WINS"
    CLIENT_WINS = "CLIENT_WINS"
    SERVER_WINS = "SERVER_WINS"


class PatchOperation(BaseModel):
    """
    Represents an atomic field modification within a state delta.
    Supports replace, add, increment (for inventories), and append (for event logs).
    """
    op: str = Field(description="Operation type: 'replace', 'increment', 'append', 'remove'")
    path: str = Field(description="JSON dot-separated path e.g. 'inventory.painkiller_50mg' or 'logs'")
    value: Any = Field(default=None, description="The payload or change value")
    previous_value: Optional[Any] = Field(default=None, description="The previous value known to client")


class PatchDelta(BaseModel):
    """Encapsulates state changes produced by the Edge Diff Engine."""
    delta_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    entity_id: str = Field(description="Identifier of the synchronized entity e.g. 'incident_alpha'")
    baseline_version: int = Field(description="Version of state on which this delta was generated")
    operations: List[PatchOperation] = Field(default_factory=list)
    state_snapshot: Dict[str, Any] = Field(default_factory=dict, description="Full state snapshot at edge")
    created_at: str = Field(default_factory=utc_now_iso)
    origin_node_id: str = Field(description="ID of the edge node that produced this delta")
    intent_summary: Optional[str] = Field(default=None, description="Semantic description of action e.g. 'Administered painkiller'")
    priority: int = Field(default=0, ge=0, le=100, description="Synchronization priority from 0 (lowest) to 100 (highest)")
    signature_version: Optional[int] = Field(default=None, ge=1)
    signature_key_id: Optional[str] = None
    signature: Optional[str] = None

    @model_validator(mode="after")
    def validate_signature_metadata(self):
        signature_fields = (
            self.signature_version,
            self.signature_key_id,
            self.signature,
        )
        if any(value is not None for value in signature_fields) and not all(
            value is not None for value in signature_fields
        ):
            raise ValueError("Delta signature metadata must be provided together")
        return self


class SyncPayload(BaseModel):
    """Payload sent from Edge Node to Central Server /api/sync endpoint."""
    sync_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    node_id: str
    entity_id: str
    baseline_version: int
    delta: PatchDelta
    timestamp: str = Field(default_factory=utc_now_iso)

    @model_validator(mode="after")
    def validate_delta_identity(self):
        if self.delta.entity_id != self.entity_id:
            raise ValueError(
                "Top-level entity_id must match delta.entity_id"
            )
        if self.delta.baseline_version != self.baseline_version:
            raise ValueError(
                "Top-level baseline_version must match delta.baseline_version"
            )
        return self


class ConflictReport(BaseModel):
    """Information when server state diverged from edge baseline."""
    conflict_detected: bool
    entity_id: str
    server_version: int
    edge_baseline_version: int
    server_state: Dict[str, Any]
    edge_state: Dict[str, Any]
    conflicting_fields: List[str] = Field(default_factory=list)


class ReconciliationResult(BaseModel):
    """Result produced by the Antigravity Agent or fallback reconciler."""
    success: bool
    merged_state: Dict[str, Any]
    resolution_notes: str = Field(description="Human-readable explanation of why fields were merged this way")
    applied_rules: List[str] = Field(default_factory=list)
    resolved_by: str = Field(default="AntigravityAgent")
    timestamp: str = Field(default_factory=utc_now_iso)


class SyncResponse(BaseModel):
    """Response returned by Central Server to Edge Node."""
    status: str = Field(description="'COMMITTED_DIRECT' | 'MERGED_VIA_AGENT' | 'REJECTED'")
    entity_id: str
    new_version: int
    current_state: Dict[str, Any]
    conflict_detected: bool = False
    reconciliation: Optional[ReconciliationResult] = None
    server_timestamp: str = Field(default_factory=utc_now_iso)


class AuditLogEntry(BaseModel):
    """Persistent audit entry of state transitions & conflict merges."""
    log_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    entity_id: str
    from_version: int
    to_version: int
    trigger_node_id: str
    was_conflict: bool
    resolution_type: str
    notes: Optional[str] = None
    created_at: str = Field(default_factory=utc_now_iso)
