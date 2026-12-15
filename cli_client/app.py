"""
Interactive Edge Node Terminal Application (Phase 3 Presentation Layer).
Built with Python 'rich' library.
Features:
- Colored visual status headers (Node ID, Network Status [ONLINE / OFFLINE], Buffer Count).
- Flashing [RED] network drop alerts.
- Flashing [GREEN] successful synchronization indicators.
- Interactive actions (Medical Triage, Inventory consumption, Supply changes).
- Local SQLite offline queue inspector.
"""

import argparse
import os
import sys
import time
from typing import Dict, Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.prompt import Prompt, Confirm
from rich.layout import Layout
from rich.live import Live

from edge.simulator import EdgeDevice
from edge.buffer import EdgeBuffer
from transport.client import NetworkDroppedException

console = Console()


class EdgeTerminalApp:
    def __init__(
        self,
        node_id: str = "Camp_A_Medic",
        entity_id: str = "incident_sector_7",
        server_url: str = os.environ.get(
            "SYNC_SERVER_URL",
            "http://127.0.0.1:8000",
        ),
    ):
        self.node_id = node_id
        self.entity_id = entity_id
        self.server_url = server_url
        self.device = EdgeDevice(
            node_id=self.node_id,
            db_path=f"edge_buffer_{self.node_id}.db",
            server_url=self.server_url,
            api_token=os.environ.get("SYNC_API_TOKEN") or None
        )
        self._ensure_initial_state()

    def _ensure_initial_state(self):
        """Fetch or initialize local working state."""
        cached = self.device.buffer.get_baseline(self.entity_id)
        if not cached:
            # Try to fetch from server if reachable, otherwise seed local baseline
            try:
                state_data = self.device.transport.fetch_state(self.entity_id)
                if state_data:
                    self.device.load_initial_baseline(
                        entity_id=self.entity_id,
                        version=state_data.get("version", 1),
                        state=state_data.get("state", {})
                    )
            except Exception:
                # Seed local fallback baseline
                initial_seed = {
                    "incident_id": self.entity_id,
                    "status": "STABLE",
                    "supplies": 100,
                    "energy_capacity": 85,
                    "medicine_count": 50,
                    "inventory": {
                        "painkiller_50mg": 100,
                        "bandage_pack": 50,
                        "saline_iv": 20
                    },
                    "triage": {
                        "patient_id": "P-101",
                        "urgency": "STABLE",
                        "condition": "Field intake pending"
                    },
                    "patient_logs": [
                        {"timestamp": "2026-08-31T08:00:00Z", "note": "Initial camp intake"}
                    ]
                }
                self.device.load_initial_baseline(self.entity_id, 1, initial_seed)

    def print_header(self):
        is_online = self.device.transport.is_online
        stats = self.device.buffer.get_queue_stats()
        pending_count = stats.get("PENDING", 0) + stats.get("FAILED", 0)
        baseline_v = self.device.get_baseline_version(self.entity_id)

        net_status = "[bold white on green]  ONLINE  [/bold white on green]" if is_online else "[bold white on red]  OFFLINE (Link Dropped)  [/bold white on red]"
        queue_badge = f"[bold yellow]{pending_count} items pending[/bold yellow]" if pending_count > 0 else "[green]Queue Empty[/green]"

        header_text = (
            f"[bold cyan]NODE:[/bold cyan] [bold white]{self.node_id}[/bold white]  |  "
            f"[bold cyan]TARGET ENTITY:[/bold cyan] [yellow]{self.entity_id}[/yellow] (Base v{baseline_v})\n"
            f"[bold cyan]CONNECTIVITY:[/bold cyan] {net_status}  |  "
            f"[bold cyan]SQLITE BUFFER:[/bold cyan] {queue_badge}"
        )
        console.print(Panel(header_text, title="[bold bright_blue]AGENTIC EDGE NODE - FIELD TERMINAL[/bold bright_blue]", border_style="blue"))

    def show_current_state(self):
        state = self.device.get_current_working_state(self.entity_id)
        table = Table(title="Local Working State (Field View)", border_style="cyan")
        table.add_column("Property", style="magenta")
        table.add_column("Value", style="white")

        table.add_row("Status", str(state.get("status", "N/A")))
        table.add_row("Supplies Total", str(state.get("supplies", "N/A")))
        table.add_row("Medicine Count", str(state.get("medicine_count", "N/A")))
        table.add_row("Energy Capacity", str(state.get("energy_capacity", "N/A")))

        triage = state.get("triage", {})
        if triage:
            urgency_color = "red" if triage.get("urgency") == "CRITICAL" else "yellow" if triage.get("urgency") == "WARNING" else "green"
            table.add_row("Triage Urgency", f"[{urgency_color}]{triage.get('urgency', 'N/A')}[/{urgency_color}]")
            table.add_row("Patient Condition", str(triage.get("condition", "N/A")))

        inv = state.get("inventory", {})
        if inv:
            inv_str = ", ".join([f"{k}: {v}" for k, v in inv.items()])
            table.add_row("Inventory Sub-items", inv_str)

        logs = state.get("patient_logs", state.get("medical_logs", []))
        table.add_row("Total Log Entries", str(len(logs)))

        console.print(table)

    def action_toggle_network(self):
        current = self.device.transport.is_online
        new_status = not current
        self.device.set_online(new_status)
        if not new_status:
            console.print("\n[bold red on black] ⚠ ⚠ ⚠ NETWORK DISCONNECTED: ENTERED OFFLINE MODE ⚠ ⚠ ⚠ [/bold red on black]")
            console.print("[dim red]All subsequent field actions will be differential-diffed and buffered in SQLite.[/dim red]\n")
        else:
            console.print("\n[bold green on black] ✓ ✓ ✓ NETWORK RE-ESTABLISHED: ONLINE MODE ACTIVE ✓ ✓ ✓ [/bold green on black]")
            console.print("[dim green]Ready to push buffered patches to Central Server.[/dim green]\n")
        time.sleep(1)

    def action_administer_medication(self):
        console.print("\n[bold yellow]--- Log Medical Emergency Action ---[/bold yellow]")
        patient_id = Prompt.ask("Patient ID", default="P-101")
        medication = Prompt.ask("Medication Name", default="painkiller_50mg")
        dosage = int(Prompt.ask("Dosage Amount (Deducted from stock)", default="50"))
        urgency = Prompt.ask("Triage Urgency", choices=["STABLE", "WARNING", "CRITICAL"], default="CRITICAL")
        notes = Prompt.ask("Clinical Notes", default="Patient acute trauma shock; administered emergency dose.")

        delta = self.device.log_medical_treatment(
            entity_id=self.entity_id,
            patient_id=patient_id,
            medication=medication,
            dosage_mg=dosage,
            triage_level=urgency,
            doctor_or_medic=self.node_id,
            notes=notes
        )

        # Also update top-level status & medicine count for Rule 1 & Rule 2
        def update_top_level(s: Dict[str, Any]):
            s["status"] = urgency
            curr_med = s.get("medicine_count", 50)
            s["medicine_count"] = max(0, curr_med - dosage)
            curr_sup = s.get("supplies", 100)
            s["supplies"] = max(0, curr_sup - 10)
            if "patient_logs" not in s:
                s["patient_logs"] = []
            s["patient_logs"].append({
                "patient_id": patient_id,
                "action": f"Administered {dosage} {medication}",
                "urgency": urgency,
                "actor": self.node_id,
                "notes": notes
            })

        self.device.apply_action(
            self.entity_id,
            update_top_level,
            intent_summary=f"Emergency {medication} administration",
            priority=90
        )

        console.print(f"[bold green]✓ Action recorded locally![/bold green] Differential delta saved to [yellow]edge_buffer.db[/yellow]")
        console.print(f"[dim]Delta operations count: {len(delta.operations)}[/dim]")

    def action_consume_supplies(self):
        console.print("\n[bold yellow]--- Consume / Restock Inventory ---[/bold yellow]")
        amount = int(Prompt.ask("Supply consumption amount (negative for deduction)", default="-15"))
        reason = Prompt.ask("Reason / Notes", default="Field camp routine operational use")

        def mutate_supplies(s: Dict[str, Any]):
            curr = s.get("supplies", 100)
            s["supplies"] = max(0, curr + amount)
            curr_energy = s.get("energy_capacity", 80)
            s["energy_capacity"] = max(0, curr_energy - 5)
            if "patient_logs" not in s:
                s["patient_logs"] = []
            s["patient_logs"].append({
                "action": f"Supplies adjustment: {amount:+d}",
                "actor": self.node_id,
                "notes": reason
            })

        self.device.apply_action(self.entity_id, mutate_supplies, intent_summary=f"Supplies change: {amount}")
        console.print(f"[bold green]✓ Inventory change buffered locally![/bold green]")

    def action_push_sync(self):
        console.print("\n[bold cyan]Pushing pending SQLite buffer to Central Server /api/sync...[/bold cyan]")
        stats_before = self.device.buffer.get_queue_stats()
        pending_before = stats_before.get("PENDING", 0) + stats_before.get("FAILED", 0)

        if pending_before == 0:
            console.print("[dim yellow]No pending items in SQLite buffer queue.[/dim yellow]")
            return

        try:
            synced = self.device.trigger_sync()
            if synced > 0:
                console.print(f"[bold white on green] ✓ SYNC SUCCESSFUL: {synced} delta(s) synchronized! [/bold white on green]")
                console.print(f"[green]Authoritative baseline updated to version {self.device.get_baseline_version(self.entity_id)}[/green]")
            else:
                if not self.device.transport.is_online:
                    console.print("[bold white on red] ✕ SYNC FAILED: Device is currently OFFLINE. Delta retained safely in SQLite buffer. [/bold white on red]")
                else:
                    console.print("[yellow]Sync attempt completed without transmission.[/yellow]")
        except Exception as e:
            console.print(f"[bold red]Sync Exception: {e}[/bold red]")

    def show_buffer_queue(self):
        items = self.device.buffer.get_pending_items(limit=20)
        table = Table(title=f"Local SQLite Queue Items ({self.node_id})", border_style="yellow")
        table.add_column("Q ID", style="cyan")
        table.add_column("Delta ID", style="magenta")
        table.add_column("Base v", style="green")
        table.add_column("Ops Count", style="white")
        table.add_column("Intent", style="dim")
        table.add_column("Retries", style="red")

        for it in items:
            table.add_row(
                str(it["queue_id"]),
                it["delta_id"][:8] + "...",
                str(it["baseline_version"]),
                str(len(it["delta"].operations)),
                it["delta"].intent_summary or "N/A",
                str(it["retry_count"])
            )

        console.print(table)

    def run_menu(self):
        while True:
            console.clear()
            self.print_header()
            self.show_current_state()

            console.print("\n[bold cyan]ACTIONS:[/bold cyan]")
            console.print("  [bold 1]1.[/bold 1] 🩺 Log Emergency Medical Treatment (Triage + Dosage)")
            console.print("  [bold 2]2.[/bold 2] 📦 Consume / Restock Supplies")
            console.print("  [bold 3]3.[/bold 3] ⚡ Toggle Network (Online <-> Offline Drop Simulation)")
            console.print("  [bold 4]4.[/bold 4] 🔄 Force Push Sync to Central Server")
            console.print("  [bold 5]5.[/bold 5] 📋 Inspect Offline SQLite Buffer Queue")
            console.print("  [bold q]q.[/bold q] Exit Terminal")

            choice = Prompt.ask("\nSelect action", choices=["1", "2", "3", "4", "5", "q"], default="1")

            if choice == "1":
                self.action_administer_medication()
                Prompt.ask("\nPress Enter to continue...")
            elif choice == "2":
                self.action_consume_supplies()
                Prompt.ask("\nPress Enter to continue...")
            elif choice == "3":
                self.action_toggle_network()
            elif choice == "4":
                self.action_push_sync()
                Prompt.ask("\nPress Enter to continue...")
            elif choice == "5":
                self.show_buffer_queue()
                Prompt.ask("\nPress Enter to continue...")
            elif choice == "q":
                console.print("[dim]Exiting Edge Terminal. Bye![/dim]")
                break


def main():
    parser = argparse.ArgumentParser(description="Edge Node Terminal Application")
    parser.add_argument("--node-id", default="Camp_A_Medic", help="Unique Edge Node Identifier")
    parser.add_argument("--entity-id", default="incident_sector_7", help="Target synchronized entity ID")
    parser.add_argument(
        "--server",
        default=os.environ.get("SYNC_SERVER_URL", "http://127.0.0.1:8000"),
        help="Central hub or local site-gateway URL",
    )
    args = parser.parse_args()

    app = EdgeTerminalApp(node_id=args.node_id, entity_id=args.entity_id, server_url=args.server)
    app.run_menu()


if __name__ == "__main__":
    main()
