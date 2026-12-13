import matplotlib.pyplot as plt
import matplotlib.patches as patches
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

def create_modern_architecture_diagram(output_path="architecture_diagram.png"):
    # Set high resolution widescreen canvas
    fig, ax = plt.subplots(figsize=(16, 7.6), dpi=300)
    ax.set_xlim(0, 16)
    ax.set_ylim(0, 7.6)
    ax.axis('off')
    fig.patch.set_facecolor('#FFFFFF')

    # Color Tokens
    # 1. Edge Client Palette (Modern Indigo / Sky)
    C_EDGE_BG = '#F8FAFC'
    C_EDGE_BORDER = '#4F46E5'
    C_EDGE_HEADER = '#4338CA'
    C_EDGE_CARD_BORDER = '#C7D2FE'

    # 2. Central Server Palette (Modern Emerald / Teal)
    C_SRV_BG = '#F8FAFC'
    C_SRV_BORDER = '#059669'
    C_SRV_HEADER = '#047857'
    C_SRV_CARD_BORDER = '#A7F3D0'

    # 3. Semantic Reconciliation Engine Palette (Modern Violet / Purple)
    C_SRE_BG = '#F8FAFC'
    C_SRE_BORDER = '#7C3AED'
    C_SRE_HEADER = '#6D28D9'

    # Text Colors
    C_TEXT_DARK = '#0F172A'
    C_TEXT_MUTED = '#475569'

    def draw_card(x, y, w, h, bg_color, border_color, radius=0.15, shadow=True, linewidth=1.5):
        if shadow:
            s_box = FancyBboxPatch((x + 0.04, y - 0.04), w, h,
                                   boxstyle=f"round,pad=0.015,rounding_size={radius}",
                                   facecolor='#E2E8F0', edgecolor='none', alpha=0.6, zorder=1)
            ax.add_patch(s_box)
        box = FancyBboxPatch((x, y), w, h,
                             boxstyle=f"round,pad=0.015,rounding_size={radius}",
                             facecolor=bg_color, edgecolor=border_color, linewidth=linewidth, zorder=2)
        ax.add_patch(box)

    def draw_header_badge(x, y, w, h, title, subtitle="", bg_color='#4338CA'):
        badge = FancyBboxPatch((x, y), w, h,
                               boxstyle=f"round,pad=0.015,rounding_size={0.12}",
                               facecolor=bg_color, edgecolor='none', zorder=3)
        ax.add_patch(badge)
        if subtitle:
            ax.text(x + w/2, y + h*0.62, title, ha='center', va='center',
                    fontsize=11, fontweight='bold', color='#FFFFFF', zorder=4, family='sans-serif')
            ax.text(x + w/2, y + h*0.25, subtitle, ha='center', va='center',
                    fontsize=8.5, fontweight='bold', color='#E0E7FF', zorder=4, family='sans-serif')
        else:
            ax.text(x + w/2, y + h*0.5, title, ha='center', va='center',
                    fontsize=11, fontweight='bold', color='#FFFFFF', zorder=4, family='sans-serif')

    # =========================================================================
    # 1. TIER 1: OFFLINE EDGE CLIENT (LEFT CONTAINER)
    # =========================================================================
    draw_card(0.4, 0.4, 4.3, 6.8, '#F8FAFC', C_EDGE_BORDER, radius=0.22, linewidth=1.8)
    draw_header_badge(0.65, 6.55, 3.8, 0.52, "OFFLINE EDGE CLIENT NODE", "Embedded Local Operations & Delta Buffering", C_EDGE_HEADER)

    # 1.1 Local SQLite Storage Card
    draw_card(0.65, 4.6, 3.8, 1.75, '#FFFFFF', C_EDGE_CARD_BORDER, radius=0.12)
    ax.text(0.85, 6.08, "1. Local SQLite Buffer (WAL Mode)", fontsize=9.5, fontweight='bold', color='#1E1B4B', zorder=5)
    ax.text(0.85, 5.75, "• Microsecond write commits (<50ms latency)", fontsize=8, color=C_TEXT_MUTED, zorder=5)
    ax.text(0.85, 5.45, "• Full ACID transactional consistency offline", fontsize=8, color=C_TEXT_MUTED, zorder=5)
    ax.text(0.85, 5.15, "• Atomic mutation queue (PENDING / IN_FLIGHT)", fontsize=8, color=C_TEXT_MUTED, zorder=5)
    ax.text(0.85, 4.85, "• Guaranteed local durability without uplink", fontsize=8, color='#4338CA', fontweight='bold', zorder=5)

    # 1.2 Three-Way Diff Engine Card
    draw_card(0.65, 2.55, 3.8, 1.75, '#FFFFFF', C_EDGE_CARD_BORDER, radius=0.12)
    ax.text(0.85, 4.03, "2. Three-Way Diff Engine", fontsize=9.5, fontweight='bold', color='#1E1B4B', zorder=5)
    ax.text(0.85, 3.7, "• Formulates Delta: Δ = Diff(S_base, S_edge)", fontsize=8, fontweight='bold', color='#3730A3', zorder=5)
    ax.text(0.85, 3.4, "• Generates compact JSON operational deltas", fontsize=8, color=C_TEXT_MUTED, zorder=5)
    ax.text(0.85, 3.1, "• Granular ops: replace, increment, append", fontsize=8, color=C_TEXT_MUTED, zorder=5)
    ax.text(0.85, 2.8, "• Minimizes edge bandwidth & payload size", fontsize=8, color='#4338CA', fontweight='bold', zorder=5)

    # 1.3 Asynchronous Sync Worker Card
    draw_card(0.65, 0.55, 3.8, 1.7, '#FFFFFF', C_EDGE_CARD_BORDER, radius=0.12)
    ax.text(0.85, 1.98, "3. Asynchronous Sync Worker", fontsize=9.5, fontweight='bold', color='#1E1B4B', zorder=5)
    ax.text(0.85, 1.65, "• Proactive uplink connectivity monitoring", fontsize=8, color=C_TEXT_MUTED, zorder=5)
    ax.text(0.85, 1.35, "• Exponential backoff retry on transmission fail", fontsize=8, color=C_TEXT_MUTED, zorder=5)
    ax.text(0.85, 1.05, "• Dispatches queued payloads upon reconnect", fontsize=8, color=C_TEXT_MUTED, zorder=5)
    ax.text(0.85, 0.75, "• Ingests authoritative server reconciliation", fontsize=8, color='#4338CA', fontweight='bold', zorder=5)

    # Internal Edge Vertical Flow Arrows
    ax.add_patch(FancyArrowPatch((2.55, 4.6), (2.55, 4.3), arrowstyle='-|>', mutation_scale=12,
                                 color='#4F46E5', linewidth=1.6, zorder=6))
    ax.add_patch(FancyArrowPatch((2.55, 2.55), (2.55, 2.25), arrowstyle='-|>', mutation_scale=12,
                                 color='#4F46E5', linewidth=1.6, zorder=6))

    # =========================================================
    # 2. TIER 2: CENTRAL SYNCHRONIZATION SERVER (TOP RIGHT)
    # =========================================================
    draw_card(6.1, 4.05, 9.5, 3.15, '#F8FAFC', C_SRV_BORDER, radius=0.22, linewidth=1.8)
    draw_header_badge(6.35, 6.6, 9.0, 0.48, "CENTRAL SYNCHRONIZATION SERVER (FastAPI HUB)",
                      "High-Throughput Authoritative Ingestion & Conflict Classification", C_SRV_HEADER)

    # 2.1 REST Sync API Card
    draw_card(6.35, 4.25, 2.7, 2.15, '#FFFFFF', C_SRV_CARD_BORDER, radius=0.12)
    ax.text(6.5, 6.12, "REST Sync Endpoints", fontsize=9.5, fontweight='bold', color='#064E3B', zorder=5)
    ax.text(6.5, 5.8, "• POST /api/sync", fontsize=8, fontweight='bold', color='#047857', zorder=5)
    ax.text(6.5, 5.5, "• GET /api/state/{id}", fontsize=8, color=C_TEXT_MUTED, zorder=5)
    ax.text(6.5, 5.2, "• GET /api/audit-logs", fontsize=8, color=C_TEXT_MUTED, zorder=5)
    ax.text(6.5, 4.9, "• Sub-150ms processing", fontsize=8, color=C_TEXT_MUTED, zorder=5)
    ax.text(6.5, 4.55, "FastAPI Async Engine", fontsize=8, fontweight='bold', color='#059669', zorder=5)

    # 2.2 Version Divergence Detector Card
    draw_card(9.3, 4.25, 3.1, 2.15, '#FFFFFF', C_SRV_CARD_BORDER, radius=0.12)
    ax.text(9.45, 6.12, "Conflict Detector", fontsize=9.5, fontweight='bold', color='#064E3B', zorder=5)
    ax.text(9.45, 5.8, "• Inspects version alignment:", fontsize=8, color=C_TEXT_MUTED, zorder=5)
    ax.text(9.45, 5.5, "  If V_edge_baseline == V_server", fontsize=7.8, fontweight='bold', color='#047857', family='monospace', zorder=5)
    ax.text(9.65, 5.25, "  -> Fast Commit (No Skew)", fontsize=7.5, color='#059669', zorder=5)
    ax.text(9.45, 4.85, "• If V_edge_baseline != V_server", fontsize=7.8, fontweight='bold', color='#DC2626', family='monospace', zorder=5)
    ax.text(9.65, 4.6, "  -> Route to Semantic Engine", fontsize=7.5, color='#DC2626', zorder=5)

    # 2.3 Authoritative Database Store Card
    draw_card(12.65, 4.25, 2.7, 2.15, '#FFFFFF', C_SRV_CARD_BORDER, radius=0.12)
    ax.text(12.8, 6.12, "Authoritative DB", fontsize=9.5, fontweight='bold', color='#064E3B', zorder=5)
    ax.text(12.8, 5.8, "• Canonical Global State", fontsize=8, color=C_TEXT_MUTED, zorder=5)
    ax.text(12.8, 5.5, "• Strict Version Counter", fontsize=8, color=C_TEXT_MUTED, zorder=5)
    ax.text(12.8, 5.2, "• Immutable Audit Ledger", fontsize=8, color=C_TEXT_MUTED, zorder=5)
    ax.text(12.8, 4.9, "• Zero silent data loss", fontsize=8, color=C_TEXT_MUTED, zorder=5)
    ax.text(12.8, 4.55, "Transactional Integrity", fontsize=8, fontweight='bold', color='#059669', zorder=5)

    # Internal Server Arrow: API -> Detector
    ax.add_patch(FancyArrowPatch((9.05, 5.3), (9.3, 5.3), arrowstyle='-|>', mutation_scale=12,
                                 color='#059669', linewidth=1.6, zorder=6))

    # Internal Server Arrow: Clean Fast Commit (Detector -> DB)
    ax.add_patch(FancyArrowPatch((12.4, 5.3), (12.65, 5.3), arrowstyle='-|>', mutation_scale=12,
                                 color='#059669', linewidth=1.6, zorder=6))
    badge_clean = FancyBboxPatch((12.15, 5.5), 0.72, 0.26, boxstyle="round,pad=0.01,rounding_size=0.06",
                                 facecolor='#ECFDF5', edgecolor='#10B981', linewidth=0.8, zorder=7)
    ax.add_patch(badge_clean)
    ax.text(12.51, 5.63, "No Skew", fontsize=6.5, ha='center', va='center', fontweight='bold', color='#047857', zorder=8)

    # =========================================================
    # 3. TIER 3: SEMANTIC RECONCILIATION ENGINE (BOTTOM RIGHT)
    # =========================================================
    draw_card(6.1, 0.4, 9.5, 3.25, '#F8FAFC', C_SRE_BORDER, radius=0.22, linewidth=1.8)
    draw_header_badge(6.35, 3.12, 9.0, 0.45, "SEMANTIC RECONCILIATION ENGINE (SRE)",
                      "Domain-Aware Intent Heuristics & Contextual Agentic Fallback", C_SRE_HEADER)

    # Four Distinct Intent Heuristic Cards
    # Rule 1: Inventory Arithmetic (Emerald)
    draw_card(6.35, 0.58, 2.1, 2.4, '#ECFDF5', '#10B981', radius=0.1)
    ax.text(6.48, 2.72, "Rule 1: Inventory", fontsize=8.8, fontweight='bold', color='#065F46', zorder=5)
    ax.text(6.48, 2.48, "Arithmetic Balance", fontsize=7.8, color='#047857', zorder=5)
    ax.text(6.48, 2.15, "Preserves Balance:", fontsize=7.2, fontweight='bold', color='#065F46', zorder=5)
    ax.text(6.48, 1.9, "Δs = Vs - Vbase", fontsize=7.2, color='#1E293B', family='monospace', zorder=5)
    ax.text(6.48, 1.65, "Δe = Ve - Vbase", fontsize=7.2, color='#1E293B', family='monospace', zorder=5)
    ax.text(6.48, 1.38, "V_fin = max(0,", fontsize=7.2, color='#047857', fontweight='bold', family='monospace', zorder=5)
    ax.text(6.58, 1.15, "Vbase + Δs + Δe)", fontsize=7.2, color='#047857', fontweight='bold', family='monospace', zorder=5)
    ax.text(6.48, 0.78, "Zero Inventory Bug", fontsize=7.2, fontweight='bold', color='#059669', zorder=5)

    # Rule 2: Status Severity (Amber)
    draw_card(8.65, 0.58, 2.1, 2.4, '#FFFBEB', '#F59E0B', radius=0.1)
    ax.text(8.78, 2.72, "Rule 2: Severity", fontsize=8.8, fontweight='bold', color='#92400E', zorder=5)
    ax.text(8.78, 2.48, "Status Hierarchy", fontsize=7.8, color='#B45309', zorder=5)
    ax.text(8.78, 2.15, "Safety Preservation:", fontsize=7.2, fontweight='bold', color='#92400E', zorder=5)
    ax.text(8.78, 1.88, "CRITICAL >", fontsize=7.4, fontweight='bold', color='#DC2626', zorder=5)
    ax.text(8.78, 1.63, "WARNING >", fontsize=7.4, fontweight='bold', color='#D97706', zorder=5)
    ax.text(8.78, 1.38, "STABLE", fontsize=7.4, fontweight='bold', color='#059669', zorder=5)
    ax.text(8.78, 1.1, "S_fin = max_sev(s, e)", fontsize=7.2, color='#92400E', fontweight='bold', family='monospace', zorder=5)
    ax.text(8.78, 0.78, "No Downgrades", fontsize=7.2, fontweight='bold', color='#B45309', zorder=5)

    # Rule 3: Append Log Union (Sky Blue)
    draw_card(10.95, 0.58, 2.1, 2.4, '#F0F9FF', '#0284C7', radius=0.1)
    ax.text(11.08, 2.72, "Rule 3: Append Log", fontsize=8.8, fontweight='bold', color='#075985', zorder=5)
    ax.text(11.08, 2.48, "Audit Trail Union", fontsize=7.8, fontweight='bold', color='#0369A1', zorder=5)
    ax.text(11.08, 2.15, "Audit Preservation:", fontsize=7.2, fontweight='bold', color='#075985', zorder=5)
    ax.text(11.08, 1.88, "Union: L_srv ∪ L_edge", fontsize=7.2, color='#1E293B', family='monospace', zorder=5)
    ax.text(11.08, 1.6, "Causal Deduplication", fontsize=7.2, color='#0369A1', zorder=5)
    ax.text(11.08, 1.35, "L_fin = Dedup(∪)", fontsize=7.2, color='#075985', fontweight='bold', family='monospace', zorder=5)
    ax.text(11.08, 1.05, "Preserves Audit Trail", fontsize=7.2, color='#0284C7', fontweight='bold', zorder=5)
    ax.text(11.08, 0.78, "Zero Event Loss", fontsize=7.2, fontweight='bold', color='#0284C7', zorder=5)

    # Agentic Reconciler Fallback (Rose / Coral)
    draw_card(13.25, 0.58, 2.1, 2.4, '#FFF1F2', '#E11D48', radius=0.1)
    ax.text(13.38, 2.72, "Agentic Reconciler", fontsize=8.8, fontweight='bold', color='#9F1239', zorder=5)
    ax.text(13.38, 2.48, "Autonomous LLM", fontsize=7.8, color='#BE123C', zorder=5)
    ax.text(13.38, 2.15, "Contextual Fallback:", fontsize=7.2, fontweight='bold', color='#9F1239', zorder=5)
    ax.text(13.38, 1.88, "• Multi-variable collisions", fontsize=7.1, color=C_TEXT_MUTED, zorder=5)
    ax.text(13.38, 1.63, "• Natural language audit", fontsize=7.1, color=C_TEXT_MUTED, zorder=5)
    ax.text(13.38, 1.38, "• Structured JSON patch", fontsize=7.1, color=C_TEXT_MUTED, zorder=5)
    ax.text(13.38, 1.1, "• Foundation reasoning", fontsize=7.1, color='#9F1239', zorder=5)
    ax.text(13.38, 0.78, "Autonomous Heuristic", fontsize=7.2, fontweight='bold', color='#E11D48', zorder=5)

    # =========================================================
    # 4. CROSS-TIER CONNECTING FLOW ARROWS & BADGES
    # =========================================================
    # Edge -> Central Server (Sync Push)
    ax.add_patch(FancyArrowPatch((4.7, 5.5), (6.35, 5.5), arrowstyle='-|>', mutation_scale=15,
                                 color='#2563EB', linewidth=2.4, zorder=10))
    pill_delta = FancyBboxPatch((4.8, 5.68), 1.45, 0.34, boxstyle="round,pad=0.015,rounding_size=0.08",
                                facecolor='#EFF6FF', edgecolor='#3B82F6', linewidth=1.1, zorder=11)
    ax.add_patch(pill_delta)
    ax.text(5.52, 5.85, "HTTP Sync Delta (JSON)", fontsize=7.5, ha='center', va='center',
            fontweight='bold', color='#1D4ED8', zorder=12)

    # Central Server -> Edge (Sync Response / ACK)
    ax.add_patch(FancyArrowPatch((6.35, 4.65), (4.7, 4.65), arrowstyle='-|>', mutation_scale=15,
                                 color='#059669', linewidth=2.4, zorder=10))
    pill_ack = FancyBboxPatch((4.8, 4.2), 1.45, 0.34, boxstyle="round,pad=0.015,rounding_size=0.08",
                              facecolor='#F0FDF4', edgecolor='#10B981', linewidth=1.1, zorder=11)
    ax.add_patch(pill_ack)
    ax.text(5.52, 4.37, "ACK / State Update", fontsize=7.5, ha='center', va='center',
            fontweight='bold', color='#047857', zorder=12)

    # Conflict Detector -> Semantic Reconciler (Divergence Route)
    ax.add_patch(FancyArrowPatch((10.85, 4.25), (10.85, 3.65), arrowstyle='-|>', mutation_scale=15,
                                 color='#DC2626', linewidth=2.2, zorder=10))
    lbl_conf = FancyBboxPatch((9.6, 3.75), 2.5, 0.28, boxstyle="round,pad=0.015,rounding_size=0.06",
                              facecolor='#FEF2F2', edgecolor='#EF4444', linewidth=1, zorder=11)
    ax.add_patch(lbl_conf)
    ax.text(10.85, 3.89, "Conflict: V_edge_baseline != V_server", fontsize=7.2, ha='center', va='center',
            fontweight='bold', color='#B91C1C', zorder=12)

    # Semantic Reconciler -> DB (Commit Reconciled State)
    ax.add_patch(FancyArrowPatch((14.0, 3.65), (14.0, 4.25), arrowstyle='-|>', mutation_scale=15,
                                 color='#7C3AED', linewidth=2.2, zorder=10))
    lbl_rec = FancyBboxPatch((12.75, 3.75), 2.5, 0.28, boxstyle="round,pad=0.015,rounding_size=0.06",
                             facecolor='#FAF5FF', edgecolor='#8B5CF6', linewidth=1, zorder=11)
    ax.add_patch(lbl_rec)
    ax.text(14.0, 3.89, "Commit State + Audit Trail", fontsize=7.2, ha='center', va='center',
            fontweight='bold', color='#6D28D9', zorder=12)

    plt.tight_layout(pad=0.2)
    plt.savefig(output_path, dpi=300, facecolor='#FFFFFF', bbox_inches='tight')
    plt.close()
    print(f"Generated clean modern architecture diagram at: {output_path}")

if __name__ == "__main__":
    create_modern_architecture_diagram()
