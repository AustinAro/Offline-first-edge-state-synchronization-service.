"""
Interactive End-to-End Demonstration Scenario.
Demonstrates:
1. Baseline disaster response database setup.
2. Edge node initial sync and local caching.
3. Simulated network drop (Device goes OFFLINE).
4. Concurrent modification at Central Server (HQ update).
5. Offline Emergency Medical Action logged on Edge device (buffered to SQLite queue).
6. Network reconnection.
7. Central Server Conflict Detection & Google Antigravity Agentic Reconciliation.
8. Authoritative global persistence and edge baseline synchronization.
"""

import json
import time
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.tree import Tree
from starlette.testclient import TestClient

from core.models import SyncPayload
from server.app import app, db
from edge.simulator import EdgeDevice

console = Console()


def print_json_panel(data: dict, title: str, style: str = "cyan"):
    formatted = json.dumps(data, indent=2)
    console.print(Panel(formatted, title=f"[bold {style}]{title}[/bold {style}]", border_style=style))


def main():
    console.clear()
    console.print(Panel.fit(
        "[bold cyan]AGENTIC EDGE STATE SYNCHRONIZER[/bold cyan]\n"
        "[dim]Offline-First Differential State Synchronization with Google Antigravity Semantic Reconciliation[/dim]",
        border_style="bright_blue"
    ))

    # Initialize FastApi TestClient for direct high-speed demonstration
    client = TestClient(app)
    entity_id = "incident_sector_7"

    # Reset databases
    db.clear_all()

    # Step 1: Initial Authoritative State at Central Server
    console.print("\n[bold yellow]=== STEP 1: Central Server Initial State (Version 1) ===[/bold yellow]")
    initial_server_state = {
        "incident_id": entity_id,
        "location": "Sector 7 North Valley",
        "triage": {
            "patient_id": "P-101",
            "urgency": "ROUTINE",
            "condition": "Minor abrasions, stable"
        },
        "inventory": {
            "painkiller_50mg": 100,
            "bandage_pack": 50,
            "saline_iv": 20
        },
        "medical_logs": [
            {
                "timestamp": "2026-08-31T10:00:00Z",
                "patient_id": "P-101",
                "medication": "None",
                "triage_level": "ROUTINE",
                "provider": "HQ_Triage_Desk",
                "notes": "Initial field intake"
            }
        ]
    }
    db.initialize_entity(entity_id=entity_id, initial_state=initial_server_state, initial_version=1)
    print_json_panel(initial_server_state, "Central Server Baseline State (v1)", "blue")

    # Step 2: Field Tablet boots up and pulls initial baseline
    console.print("\n[bold yellow]=== STEP 2: Edge Node (Medic Tablet) Initialization ===[/bold yellow]")
    edge_device = EdgeDevice(node_id="tablet_medic_01", db_path="edge_buffer_demo.db")
    edge_device.buffer.clear_all()
    edge_device.load_initial_baseline(entity_id=entity_id, version=1, state=initial_server_state)
    console.print("[green]✓ Edge Tablet synchronized with Server baseline (Version 1).[/green]")

    # Step 3: Network Drop Simulation
    console.print("\n[bold red]=== STEP 3: Transport Disconnection (OFFLINE MODE) ===[/bold red]")
    edge_device.set_online(False)
    console.print("[bold red]⚠ Edge Tablet disconnected from network (In remote disaster zone).[/bold red]")

    # Step 4: Concurrent Change on Central Server by HQ
    console.print("\n[bold yellow]=== STEP 4: Concurrent Server Update by HQ Logistics (Version 2) ===[/bold yellow]")
    hq_updated_state = json.loads(json.dumps(initial_server_state))
    # HQ restocked painkiller by +20
    hq_updated_state["inventory"]["painkiller_50mg"] = 120
    hq_updated_state["medical_logs"].append({
        "timestamp": "2026-08-31T10:30:00Z",
        "action": "RESTOCK",
        "provider": "HQ_Logistics",
        "notes": "Dispatched emergency relief supply shipment"
    })
    db.commit_state(
        entity_id=entity_id,
        expected_version=1,
        new_state=hq_updated_state,
        trigger_node_id="hq_logistics_hub",
        was_conflict=False,
        resolution_type="HQ_DISPATCH",
        notes="Restocked 20 painkiller units at HQ"
    )
    console.print("[bold cyan]Central Server advanced to Version 2 while Tablet was offline![/bold cyan]")
    print_json_panel(hq_updated_state, "Server State after HQ Restock (v2)", "cyan")

    # Step 5: Disconnected Medic performs Emergency Treatment on Tablet
    console.print("\n[bold yellow]=== STEP 5: Offline Emergency Treatment Logged on Tablet ===[/bold yellow]")
    delta = edge_device.log_medical_treatment(
        entity_id=entity_id,
        patient_id="P-101",
        medication="painkiller_50mg",
        dosage_mg=50,
        triage_level="CRITICAL",
        doctor_or_medic="Dr. Sarah Chen",
        notes="Patient entered acute traumatic shock; administered emergency 50mg painkiller."
    )
    console.print(f"[bold green]✓ Action applied locally! Delta calculated against baseline v{delta.baseline_version}:[/bold green]")
    table = Table(title="Calculated Patch Operations", border_style="green")
    table.add_column("Op", style="magenta")
    table.add_column("Path", style="yellow")
    table.add_column("Value / Delta", style="white")
    for op in delta.operations:
        table.add_row(op.op, op.path, str(op.value))
    console.print(table)

    stats = edge_device.buffer.get_queue_stats()
    console.print(f"[bold yellow]Edge SQLite Queue Status: {stats}[/bold yellow]")

    # Step 6: Network Reconnection & Synchronization Push
    console.print("\n[bold green]=== STEP 6: Network Restored & Sync Triggered ===[/bold green]")
    edge_device.set_online(True)
    console.print("[green]✓ Network link established. Pushing buffered queue to Central Server /api/sync...[/green]")

    # Step 7: Push payload to Central Server
    pending = edge_device.buffer.get_pending_items()
    item = pending[0]
    payload = SyncPayload(
        node_id=edge_device.node_id,
        entity_id=item["entity_id"],
        baseline_version=item["baseline_version"],
        delta=item["delta"]
    )

    console.print(f"[cyan]→ Transmitting payload with baseline version {payload.baseline_version} to Server (Current Server version is {db.get_entity(entity_id)['version']})...[/cyan]")

    response = client.post("/api/sync", json=payload.model_dump())
    res_data = response.json()

    # Step 8: Antigravity Agentic Conflict Resolution Output
    console.print("\n[bold magenta]=== STEP 7: Google Antigravity Semantic Reconciliation Result ===[/bold magenta]")
    console.print(f"[bold green]Status: {res_data['status']}[/bold green]")
    console.print(f"[bold green]New Server Version: {res_data['new_version']}[/bold green]")
    console.print(f"[bold green]Conflict Detected: {res_data['conflict_detected']}[/bold green]")

    recon = res_data.get("reconciliation", {})
    if recon:
        console.print(Panel(
            f"[bold white]Resolved By:[/bold white] {recon.get('resolved_by')}\n"
            f"[bold white]Resolution Notes:[/bold white] {recon.get('resolution_notes')}\n"
            f"[bold white]Applied Safety Rules:[/bold white] {', '.join(recon.get('applied_rules', []))}",
            title="[bold magenta]Antigravity Agent Reasoning Log[/bold magenta]",
            border_style="magenta"
        ))

    print_json_panel(res_data["current_state"], "Authoritative Reconciled State (Version 3)", "green")

    # Step 9: Edge Baseline Update & Queue Cleanup
    edge_device.buffer.mark_synced(item["queue_id"])
    edge_device.buffer.set_baseline(entity_id, res_data["new_version"], res_data["current_state"])
    edge_device._local_uncommitted_state[entity_id] = res_data["current_state"]

    console.print("\n[bold yellow]=== STEP 8: Verification & Audit Logs ===[/bold yellow]")
    audits = db.list_audit_logs(entity_id=entity_id)
    audit_table = Table(title="Authoritative Database Audit Trail", border_style="blue")
    audit_table.add_column("From -> To", style="cyan")
    audit_table.add_column("Trigger Node", style="yellow")
    audit_table.add_column("Conflict?", style="magenta")
    audit_table.add_column("Resolution Type", style="white")
    audit_table.add_column("Notes", style="dim")

    for a in audits:
        audit_table.add_row(
            f"v{a['from_version']} -> v{a['to_version']}",
            a['trigger_node_id'],
            str(a['was_conflict']),
            a['resolution_type'],
            str(a['notes'])[:60] + "..." if len(str(a['notes'])) > 60 else str(a['notes'])
        )
    console.print(audit_table)

    final_queue_stats = edge_device.buffer.get_queue_stats()
    console.print(f"\n[bold green]Final Edge SQLite Queue Stats: {final_queue_stats}[/bold green]")
    console.print("[bold green]✓ All offline operations safely resolved and synchronized across Edge & Cloud![/bold green]\n")


if __name__ == "__main__":
    main()
