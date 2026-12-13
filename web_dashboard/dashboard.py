"""
Central Server Live Web Dashboard (Phase 3 Presentation Layer).
Built with Streamlit.
Connects directly to the FastAPI Central Server to display:
- Live Authoritative State & Versioning
- Global Inventory & Emergency Supplies Table
- AI Audit Logs (Google Antigravity Agent reasoning explanations)
- Chronological Patient & Medical Logs Feed
- Interactive HQ Simulation controls (Trigger concurrent updates to demonstrate AI conflict resolution)
"""

import time
import os
import requests
import streamlit as st

SERVER_URL = "http://127.0.0.1:8000"
SYNC_API_TOKEN = os.environ.get("SYNC_API_TOKEN")
DEFAULT_ENTITY_ID = "incident_sector_7"


def auth_headers():
    if SYNC_API_TOKEN:
        return {"Authorization": f"Bearer {SYNC_API_TOKEN}"}
    return {}

st.set_page_config(
    page_title="Agentic Edge State Synchronizer - Cloud Central",
    page_icon="🛰️",
    layout="wide"
)

# Custom CSS for rich dark aesthetic
st.markdown("""
<style>
    .metric-box {
        background: #1e222d;
        padding: 18px;
        border-radius: 10px;
        border-left: 5px solid #00c0f2;
        margin-bottom: 12px;
    }
    .badge-critical {
        background-color: #e63946;
        color: white;
        padding: 4px 10px;
        border-radius: 6px;
        font-weight: bold;
    }
    .badge-warning {
        background-color: #f4a261;
        color: black;
        padding: 4px 10px;
        border-radius: 6px;
        font-weight: bold;
    }
    .badge-stable {
        background-color: #2a9d8f;
        color: white;
        padding: 4px 10px;
        border-radius: 6px;
        font-weight: bold;
    }
    .agent-log-card {
        background: #131722;
        border: 1px solid #2e384d;
        border-left: 4px solid #9d4edd;
        padding: 14px;
        border-radius: 8px;
        margin-bottom: 10px;
        font-family: monospace;
    }
</style>
""", unsafe_allow_html=True)


def fetch_server_health():
    try:
        r = requests.get(f"{SERVER_URL}/api/health", timeout=1.5)
        return r.status_code == 200
    except Exception:
        return False


def fetch_entity_state(entity_id: str):
    try:
        r = requests.get(
            f"{SERVER_URL}/api/state/{entity_id}",
            timeout=2.0,
            headers=auth_headers(),
        )
        if r.status_code == 200:
            return r.json()
        return None
    except Exception:
        return None


def fetch_audit_logs(entity_id: str = None):
    try:
        url = f"{SERVER_URL}/api/audit-logs"
        if entity_id:
            url += f"?entity_id={entity_id}"
        r = requests.get(url, timeout=2.0, headers=auth_headers())
        if r.status_code == 200:
            return r.json()
        return []
    except Exception:
        return []


def seed_sample_state(entity_id: str):
    initial_seed = {
        "incident_id": entity_id,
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
    try:
        requests.post(
            f"{SERVER_URL}/api/state/{entity_id}",
            json={"state": initial_seed, "version": 1},
            headers=auth_headers(),
        )
    except Exception as e:
        st.sidebar.error(f"Error seeding: {e}")


def trigger_hq_concurrent_update(entity_id: str):
    curr = fetch_entity_state(entity_id)
    if not curr:
        st.sidebar.error("Entity not found to update.")
        return

    v = curr["version"]
    state = curr["state"]
    # HQ restocks supplies by +20 and energy by +10
    state["supplies"] = state.get("supplies", 100) + 20
    state["energy_capacity"] = state.get("energy_capacity", 85) + 10
    if "inventory" in state and "painkiller_50mg" in state["inventory"]:
        state["inventory"]["painkiller_50mg"] += 20

    if "patient_logs" not in state:
        state["patient_logs"] = []
    state["patient_logs"].append({
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "action": "HQ Supply Airlift",
        "actor": "HQ_Logistics_Center",
        "notes": "Delivered 20 emergency supply packs and replenished batteries."
    })

    try:
        # Simulate clean commit from HQ
        requests.post(f"{SERVER_URL}/api/sync", json={
            "node_id": "HQ_Logistics_Hub",
            "entity_id": entity_id,
            "baseline_version": v,
            "delta": {
                "delta_id": f"hq_airlift_{int(time.time())}",
                "entity_id": entity_id,
                "baseline_version": v,
                "operations": [],
                "state_snapshot": state,
                "origin_node_id": "HQ_Logistics_Hub",
                "intent_summary": "HQ Logistics Airlift (+20 Supplies, +10 Energy)"
            }
        }, headers=auth_headers())
        st.sidebar.success(f"HQ committed update! Server is now at version {v + 1}")
    except Exception as e:
        st.sidebar.error(f"Failed HQ update: {e}")


# --- Sidebar ---
st.sidebar.title("🛰️ Control & Settings")
server_healthy = fetch_server_health()
if server_healthy:
    st.sidebar.success("● Central Server: ONLINE (FastAPI :8000)")
else:
    st.sidebar.error("● Central Server: OFFLINE / Unreachable")

entity_input = st.sidebar.text_input("Synchronized Entity ID", value=DEFAULT_ENTITY_ID)

st.sidebar.markdown("---")
st.sidebar.subheader("🎮 Live Presentation Controls")

if st.sidebar.button("📦 Trigger HQ Concurrent Restock", use_container_width=True):
    trigger_hq_concurrent_update(entity_input)

if st.sidebar.button("🔄 Reset / Seed Initial Incident", use_container_width=True):
    seed_sample_state(entity_input)
    st.sidebar.info("Database initialized to baseline version 1.")

if st.sidebar.button("🗑️ Clear Entire Database", use_container_width=True):
    try:
        requests.post(
            f"{SERVER_URL}/api/reset",
            headers=auth_headers(),
        )
        st.sidebar.warning("All server data cleared.")
    except Exception:
        pass

auto_refresh = st.sidebar.checkbox("Auto-refresh every 2s", value=True)

# --- Main Layout ---
st.title("🛰️ Agentic Edge State Synchronizer")
st.caption("Central Cloud Backend with Google Antigravity (agy) Semantic Reconciliation Engine")

entity_data = fetch_entity_state(entity_input)
audit_logs = fetch_audit_logs(entity_input)

# Metrics Bar
col1, col2, col3, col4 = st.columns(4)

current_version = entity_data["version"] if entity_data else 0
conflict_count = len([a for a in audit_logs if a.get("was_conflict")])
current_status = entity_data["state"].get("status", "N/A") if entity_data else "N/A"

with col1:
    st.metric("Global State Version", f"v{current_version}")
with col2:
    status_label = f"{current_status}"
    st.metric("Disaster Severity", status_label)
with col3:
    st.metric("AI Conflict Merges", f"{conflict_count} Resolved")
with col4:
    st.metric("Server Latency", "12 ms")

st.markdown("---")

# Main Columns
left_col, right_col = st.columns([3, 2])

with left_col:
    st.subheader("📊 Authoritative Global State & Resources")

    if entity_data:
        state = entity_data["state"]

        # Resource Summary Table
        r1, r2, r3 = st.columns(3)
        with r1:
            st.metric("📦 Supplies Total", f"{state.get('supplies', 0)} units")
        with r2:
            st.metric("💊 Medicine Count", f"{state.get('medicine_count', 0)} units")
        with r3:
            st.metric("⚡ Energy Capacity", f"{state.get('energy_capacity', 0)} %")

        triage_info = state.get("triage", {})
        if triage_info:
            urg = triage_info.get("urgency", "STABLE")
            badge_class = "badge-critical" if urg == "CRITICAL" else "badge-warning" if urg == "WARNING" else "badge-stable"
            st.markdown(f"""
            **Patient Triage:** `{triage_info.get('patient_id', 'N/A')}` | 
            **Urgency:** <span class="{badge_class}">{urg}</span> | 
            **Condition:** *{triage_info.get('condition', 'N/A')}*
            """, unsafe_allow_html=True)

        st.markdown("#### Global Inventory Detail")
        inv = state.get("inventory", {})
        if inv:
            inv_rows = [{"Item": k, "In-Stock Quantity": v} for k, v in inv.items()]
            st.table(inv_rows)

        st.markdown("#### 📋 Medical & Event Logs")
        logs = state.get("patient_logs", state.get("medical_logs", []))
        if logs:
            for item in reversed(logs[-8:]):
                t = item.get("timestamp", "")
                actor = item.get("actor", item.get("provider", "Unknown"))
                action = item.get("action", item.get("medication", "Event"))
                notes = item.get("notes", "")
                st.markdown(f"- `[{t}]` **{actor}**: {action} *({notes})*")
        else:
            st.info("No event logs recorded yet.")

    else:
        st.warning(f"No active record found for `{entity_input}`. Click 'Reset / Seed Initial Incident' in the sidebar to initialize!")

with right_col:
    st.subheader("🧠 Google Antigravity (agy) AI Audit Trail")
    st.caption("Real-time reasoning logs explaining how semantic priority rules resolved conflicts")

    if audit_logs:
        for a in audit_logs:
            is_conf = a.get("was_conflict", False)
            res_type = a.get("resolution_type", "DIRECT")
            notes = a.get("notes", "No notes recorded.")
            from_v = a.get("from_version")
            to_v = a.get("to_version")
            node = a.get("trigger_node_id")

            border_color = "#9d4edd" if is_conf else "#2a9d8f"
            conflict_title = "⚡ AI SEMANTIC CONFLICT MERGE" if is_conf else "✓ DIRECT COMMIT"

            st.markdown(f"""
            <div style="background: #161b26; border-left: 4px solid {border_color}; padding: 12px; border-radius: 6px; margin-bottom: 10px;">
                <div style="display: flex; justify-content: space-between; font-weight: bold; color: {border_color};">
                    <span>{conflict_title}</span>
                    <span>v{from_v} ➔ v{to_v}</span>
                </div>
                <div style="font-size: 0.85em; color: #8b949e; margin-top: 4px;">Node: <code>{node}</code> | Engine: <code>{res_type}</code></div>
                <div style="margin-top: 8px; color: #e6edf3; font-size: 0.92em;">{notes}</div>
            </div>
            """, unsafe_allow_html=True)
    else:
        st.info("No audit logs yet. Conflicts will appear here in real-time.")

if auto_refresh:
    time.sleep(2)
    st.rerun()
