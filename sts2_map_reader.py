"""
sts2_map_reader.py
==================
Reads a Slay the Spire 2 current_run.save file and parses each act's
map as a directed node graph.

Confirmed schema (schema_version 14):
  acts[i].saved_map.points  : list of map nodes
  acts[i].saved_map.boss    : the boss node (separate entry)
  Each node:
    coord     : {col, row}
    type      : "monster" | "elite" | "rest_site" | "shop" |
                "treasure" | "event" | "unknown" | "boss"
    children  : [{col, row}, ...]   (edges to next-row nodes)
    can_modify: bool (optional)
  visited_map_coords         : [{col, row}, ...] at top level

Save file location (Windows):
  %APPDATA%/SlayTheSpire2/steam/<STEAM_ID>/profile1/saves/current_run.save

Usage:
  python sts2_map_reader.py                            # auto-detect save
  python sts2_map_reader.py path/to/current_run.save   # explicit path
  python sts2_map_reader.py --act 1                    # specific act (0-indexed)
  python sts2_map_reader.py --inspect                  # dump raw structure
  python sts2_map_reader.py --viz                      # matplotlib graph
  python sts2_map_reader.py --no-gui                   # skip weight dialog, use defaults
  python sts2_map_reader.py --mp                       # multiplayer mode
"""

import json
import os
import sys
import glob
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional
from collections import Counter


# ---------------------------------------------------------------------------
# Weight input dialog (tkinter — stdlib, no extra install needed)
# ---------------------------------------------------------------------------
DEFAULT_WEIGHTS = {
    "monster":   10.0,
    "unknown":   40.0,
    "elite":     5.0,
    "rest_site": 45.0,
    "shop":      35.0,
    "boss":      0.0,
    # treasure is always collected — fixed weight, not user-configurable
    "treasure":  0.0,
}

def ask_weights() -> dict:
    """
    Pop up a tkinter dialog to collect node-type weights.
    Returns a dict of {node_type: float}.
    Falls back to DEFAULT_WEIGHTS if tkinter unavailable or user cancels.
    """
    try:
        import tkinter as tk
        from tkinter import font as tkfont
    except ImportError:
        print("[!] tkinter not available — using default weights.")
        return dict(DEFAULT_WEIGHTS)

    result = {}
    entries = {}

    root = tk.Tk()
    root.title("STS2 Map — Node Weights")
    root.resizable(False, False)

    BG       = "#1a1a2e"
    PANEL    = "#16213e"
    ACCENT   = "#e94560"
    FG       = "#eaeaea"
    FG_DIM   = "#888888"
    ENTRY_BG = "#0f3460"

    root.configure(bg=BG)

    title_font = tkfont.Font(family="Segoe UI", size=13, weight="bold")
    label_font = tkfont.Font(family="Segoe UI", size=10)
    entry_font = tkfont.Font(family="Consolas",  size=11)
    sub_font   = tkfont.Font(family="Segoe UI", size=8)

    # header
    header = tk.Frame(root, bg=ACCENT, pady=4)
    header.pack(fill="x")
    tk.Label(header, text="⚙  Path Weight Config",
             font=title_font, bg=ACCENT, fg="white").pack()

    tk.Label(root, text="Higher weight = more desirable node type  |  Press Enter to apply",
             font=sub_font, bg=BG, fg=FG_DIM).pack(pady=(6, 2))

    DISPLAY = [
        ("monster",   "⚔  Monster",   "#e74c3c"),
        ("unknown",   "?  Unknown",   "#7f8c8d"),
        ("elite",     "!  Elite",     "#c0392b"),
        ("rest_site", "R  Rest Site", "#2ecc71"),
        ("shop",      "$  Shop",      "#f39c12"),
    ]

    form = tk.Frame(root, bg=BG, padx=24, pady=10)
    form.pack(fill="x")

    for i, (key, label, color) in enumerate(DISPLAY):
        tk.Label(form, text="  ", bg=color, width=2).grid(
            row=i, column=0, padx=(0, 10), pady=6, sticky="ns")
        tk.Label(form, text=label, font=label_font,
                 bg=BG, fg=FG, anchor="w", width=13).grid(
            row=i, column=1, sticky="w", pady=6)
        var = tk.StringVar(value=str(DEFAULT_WEIGHTS.get(key, 1.0)))
        e = tk.Entry(form, textvariable=var, font=entry_font,
                     bg=ENTRY_BG, fg=FG, insertbackground=FG,
                     relief="flat", width=6, justify="center",
                     highlightthickness=1, highlightcolor=ACCENT,
                     highlightbackground=PANEL)
        e.grid(row=i, column=2, padx=(12, 0), pady=6)
        entries[key] = var

    def on_ok():
        for key, var in entries.items():
            try:
                result[key] = float(var.get())
            except ValueError:
                result[key] = DEFAULT_WEIGHTS.get(key, 1.0)
        result["boss"] = 0.0
        root.destroy()

    def on_cancel():
        result.update(DEFAULT_WEIGHTS)
        root.destroy()

    btn_frame = tk.Frame(root, bg=BG, pady=12)
    btn_frame.pack()

    tk.Button(btn_frame, text="  Apply  ", font=label_font,
              bg=ACCENT, fg="white", relief="flat", cursor="hand2",
              activebackground="#c73652", activeforeground="white",
              padx=14, pady=6, command=on_ok).pack(side="left", padx=8)

    tk.Button(btn_frame, text="  Cancel  ", font=label_font,
              bg=PANEL, fg=FG_DIM, relief="flat", cursor="hand2",
              padx=14, pady=6, command=on_cancel).pack(side="left", padx=8)

    root.bind("<Return>", lambda e: on_ok())
    root.bind("<Escape>", lambda e: on_cancel())

    root.update_idletasks()
    w, h = root.winfo_reqwidth(), root.winfo_reqheight()
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    root.geometry(f"{w}x{h}+{(sw-w)//2}+{(sh-h)//2}")

    root.mainloop()
    return result if result else dict(DEFAULT_WEIGHTS)


# ---------------------------------------------------------------------------
# Path scoring
# ---------------------------------------------------------------------------
def score_path(path_ids: list, graph, weights: dict) -> float:
    return sum(weights.get(graph.nodes[nid].node_type, 0.0)
               for nid in path_ids if nid in graph.nodes)


def find_best_paths(graph, weights: dict) -> list:
    """
    DFS from every root to every leaf.
    Returns top-3 paths as [(score, [node_id, ...]), ...].
    Ties at the same score tier are broken randomly — one path per score level.
    """
    import random
    from collections import defaultdict

    leaves = {n.node_id for n in graph.leaves()}
    all_paths = []

    def dfs(nid, path, score):
        node = graph.nodes.get(nid)
        if node is None:
            return
        score += weights.get(node.node_type, 0.0)
        path = path + [nid]
        if not node.children or nid in leaves:
            all_paths.append((score, path))
            return
        for child_id in node.children:
            if child_id not in path:
                dfs(child_id, path, score)

    for root in graph.roots():
        dfs(root.node_id, [], 0.0)

    # Group by score, randomly pick one per tier, return top-3 tiers
    by_score = defaultdict(list)
    for score, path in all_paths:
        by_score[score].append(path)

    result = []
    for tier_score in sorted(by_score.keys(), reverse=True):
        chosen = random.choice(by_score[tier_score])
        result.append((tier_score, chosen))
        if len(result) == 3:
            break

    return result


# ---------------------------------------------------------------------------
# Node type display
# ---------------------------------------------------------------------------
NODE_ICONS = {
    "monster":   "⚔️  Monster",
    "elite":     "💀  Elite",
    "rest_site": "🔥  Rest",
    "shop":      "🛍️  Shop",
    "treasure":  "💎  Chest",
    "event":     "❓  Event",
    "unknown":   "🌀  Unknown",
    "boss":      "👑  Boss",
}
NODE_COLOURS = {
    "monster":   "#e74c3c",
    "elite":     "#c0392b",
    "rest_site": "#2ecc71",
    "shop":      "#f39c12",
    "treasure":  "#f1c40f",
    "event":     "#9b59b6",
    "unknown":   "#7f8c8d",
    "boss":      "#e91e63",
}

def icon(t: str) -> str:
    return NODE_ICONS.get(t.lower(), f"   {t}")


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------
def _nid(col: int, row: int) -> str:
    return f"{row}_{col}"


@dataclass
class MapNode:
    row: int
    col: int
    node_type: str
    node_id: str
    children: list = field(default_factory=list)
    parents:  list = field(default_factory=list)
    visited:  bool = False
    can_modify: bool = True

    @property
    def label(self) -> str:
        v = "✓" if self.visited else " "
        return f"[{v}] {icon(self.node_type)} ({self.row},{self.col})"

    @property
    def short(self) -> str:
        return f"{self.node_type}({self.row},{self.col})"


@dataclass
class MapGraph:
    nodes: dict = field(default_factory=dict)
    current_node_id: Optional[str] = None
    act_id: str = ""
    act_index: int = 0

    def get(self, row: int, col: int) -> Optional[MapNode]:
        return self.nodes.get(_nid(col, row))

    def roots(self) -> list:
        return sorted([n for n in self.nodes.values() if not n.parents],
                      key=lambda n: n.col)

    def leaves(self) -> list:
        return [n for n in self.nodes.values() if not n.children]

    def reachable_from(self, node_id: str) -> list:
        seen, queue, result = set(), [node_id], []
        while queue:
            nid = queue.pop(0)
            if nid in seen: continue
            seen.add(nid)
            n = self.nodes.get(nid)
            if n:
                result.append(n)
                queue.extend(n.children)
        return result

    def to_networkx(self):
        try:
            import networkx as nx
        except ImportError:
            print("[!] pip install networkx"); return None
        G = nx.DiGraph()
        for n in self.nodes.values():
            G.add_node(n.node_id, row=n.row, col=n.col,
                       node_type=n.node_type, visited=n.visited)
        for n in self.nodes.values():
            for c in n.children:
                G.add_edge(n.node_id, c)
        return G


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------
def parse_save(save_path: Path) -> tuple:
    save = json.loads(save_path.read_bytes())

    visited_coords = {
        _nid(v["col"], v["row"])
        for v in save.get("visited_map_coords", [])
    }

    graphs = []
    for act_idx, act in enumerate(save.get("acts", [])):
        sm = act.get("saved_map")
        if not sm:
            continue

        graph = MapGraph(act_id=act.get("id", f"ACT_{act_idx}"), act_index=act_idx)

        all_points = list(sm.get("points", []))
        if "boss" in sm:
            all_points.append(sm["boss"])

        for pt in all_points:
            coord = pt.get("coord", {})
            col, row = coord.get("col", -1), coord.get("row", -1)
            nid = _nid(col, row)
            node = MapNode(
                row=row, col=col,
                node_type=pt.get("type", "unknown"),
                node_id=nid,
                visited=(nid in visited_coords),
                can_modify=pt.get("can_modify", False),
            )
            for child_coord in pt.get("children", []):
                node.children.append(_nid(child_coord["col"], child_coord["row"]))
            graph.nodes[nid] = node

        for node in list(graph.nodes.values()):
            for child_id in node.children:
                if child_id in graph.nodes:
                    graph.nodes[child_id].parents.append(node.node_id)

        graphs.append(graph)

    return graphs, save


# ---------------------------------------------------------------------------
# Save file auto-discovery
# ---------------------------------------------------------------------------
def find_save_file(mp = False) -> Optional[Path]:
    candidates = []
    if mp:
        for env_var in ("APPDATA", "LOCALAPPDATA"):
            base = os.environ.get(env_var, "")
            if not base:
                continue
            for sub in ("profile1", "modded/profile1"):
                pat = os.path.join(base, "SlayTheSpire2", "steam", "*",
                                sub, "saves", "current_run_mp.save")
                candidates.extend(glob.glob(pat))
        linux = Path.home() / ".local/share/Steam/steamapps/compatdata/2868840/pfx/drive_c/users/steamuser/AppData/Roaming/SlayTheSpire2/steam"
        if linux.exists():
            candidates.extend(str(p) for p in linux.glob("*/profile1/saves/current_run_mp.save"))
        if not candidates:
            return None
    else:
        for env_var in ("APPDATA", "LOCALAPPDATA"):
            base = os.environ.get(env_var, "")
            if not base:
                continue
            for sub in ("profile1", "modded/profile1"):
                pat = os.path.join(base, "SlayTheSpire2", "steam", "*",
                                sub, "saves", "current_run.save")
                candidates.extend(glob.glob(pat))
        linux = Path.home() / ".local/share/Steam/steamapps/compatdata/2868840/pfx/drive_c/users/steamuser/AppData/Roaming/SlayTheSpire2/steam"
        if linux.exists():
            candidates.extend(str(p) for p in linux.glob("*/profile1/saves/current_run.save"))
        if not candidates:
            return None

    return Path(max(candidates, key=os.path.getmtime))


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
def render_grid(graph: MapGraph, best_path_ids: set = None) -> None:
    if not graph.nodes:
        print("  (empty graph)"); return
    max_row = max(n.row for n in graph.nodes.values())
    print(f"\n{'='*60}")
    print(f"  ACT {graph.act_index}  |  {graph.act_id}  |  {len(graph.nodes)} nodes")
    print(f"{'='*60}\n")
    for row in range(max_row + 1):
        row_nodes = sorted([n for n in graph.nodes.values() if n.row == row],
                           key=lambda n: n.col)
        if not row_nodes:
            continue
        parts = []
        for n in row_nodes:
            if n.node_id == graph.current_node_id:   m = "▶"
            elif n.visited:                           m = "·"
            elif best_path_ids and n.node_id in best_path_ids: m = "★"
            else:                                     m = " "
            short = n.node_type[:3].upper()
            parts.append(f"{m}{short}c{n.col}")
        print(f"  Row {row:2d} │ " + "  ".join(parts))
    print()
    print("  Legend: ▶=current  ·=visited  ★=best path  space=future")
    print("  Types:  MON=monster  ELI=elite  RES=rest_site  SHO=shop")
    print("          TRE=treasure  EVE=event  UNK=unknown  BOS=boss")
    print()


def render_adjacency(graph: MapGraph) -> None:
    print("--- Adjacency List ---\n")
    max_row = max((n.row for n in graph.nodes.values()), default=0)
    for row in range(max_row + 1):
        for n in sorted([n for n in graph.nodes.values() if n.row == row],
                        key=lambda n: n.col):
            ch_str = " -> " + ", ".join(
                graph.nodes[c].short if c in graph.nodes else c
                for c in n.children
            ) if n.children else ""
            print(f"  {n.label}{ch_str}")
    print()


def render_best_paths(best_paths: list, graph: MapGraph, weights: dict, top_n: int = 3) -> None:
    print(f"--- Top {top_n} Paths (by weight score) ---\n")
    print("  Weights used: " +
          "  ".join(f"{k}={v}" for k, v in weights.items() if k not in ("boss", "treasure")))
    print()
    for rank, (score, path) in enumerate(best_paths[:top_n], 1):
        nodes = [graph.nodes[nid] for nid in path if nid in graph.nodes]
        node_str = " → ".join(f"{n.node_type[:3].upper()}({n.row},{n.col})" for n in nodes)
        print(f"  #{rank}  Score: {score:.1f}")
        print(f"       {node_str}")
        print()


def render_summary(graph: MapGraph) -> None:
    print("--- Summary ---\n")
    counts = Counter(n.node_type for n in graph.nodes.values())
    for nt, cnt in sorted(counts.items(), key=lambda x: -x[1]):
        print(f"  {icon(nt):30s}: {cnt}")
    print(f"\n  Total nodes    : {len(graph.nodes)}")
    print(f"  Entry points   : {len(graph.roots())}")
    print(f"  Leaf nodes     : {len(graph.leaves())}")
    print(f"  Visited        : {sum(1 for n in graph.nodes.values() if n.visited)}")
    print()


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
def export_edge_list(graph: MapGraph, out_path: Path) -> None:
    lines = ["# source_id\ttarget_id\tsource_type\ttarget_type\tsource_visited"]
    for n in graph.nodes.values():
        for cid in n.children:
            ch = graph.nodes.get(cid)
            lines.append(f"{n.node_id}\t{cid}\t{n.node_type}\t"
                         f"{ch.node_type if ch else '?'}\t{n.visited}")
    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"  Edge list -> {out_path}")


def export_node_list(graph: MapGraph, out_path: Path) -> None:
    lines = ["# node_id\trow\tcol\ttype\tvisited\tcan_modify\tchildren"]
    for n in sorted(graph.nodes.values(), key=lambda x: (x.row, x.col)):
        ch = "|".join(n.children)
        lines.append(f"{n.node_id}\t{n.row}\t{n.col}\t{n.node_type}\t"
                     f"{n.visited}\t{n.can_modify}\t{ch}")
    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"  Node list -> {out_path}")


# ---------------------------------------------------------------------------
# Visualisation — image plot with top-3 routes
# ---------------------------------------------------------------------------
ROUTE_COLOURS = [
    ("#e74c3c", "#ff9999"),   # rank 1 — red
    ("#27ae60", "#99ffbb"),   # rank 2 — green
    ("#2980b9", "#99ccff"),   # rank 3 — blue
]

def plot_map(graph: MapGraph, top_paths: list, out_path=None) -> None:
    """
    Draw the full map as a node/edge image.
    top_paths: [(score, [node_id, ...]), ...] — up to 3 entries.
    Saves to out_path (Path) if given, otherwise displays interactively.
    """
    try:
        import matplotlib
        import matplotlib.pyplot as plt
        import matplotlib.patches as mpatches
        import matplotlib.patheffects as pe
        from matplotlib.lines import Line2D
    except ImportError:
        print("[!] pip install matplotlib networkx"); return

    G = graph.to_networkx()
    if G is None: return

    # Layout: x = col, y = row — row 0 at bottom, boss (highest row) at top
    X_SCALE, Y_SCALE = 2.5, 2.0
    max_col = max(G.nodes[nid]["col"] for nid in G.nodes())
    max_row = max(G.nodes[nid]["row"] for nid in G.nodes())
    pos = {nid: (G.nodes[nid]["col"] * X_SCALE,
                 G.nodes[nid]["row"] * Y_SCALE)
           for nid in G.nodes()}

    fig, ax = plt.subplots(figsize=(18, 24))
    ax.set_facecolor("#0d0d1a")
    fig.patch.set_facecolor("#0d0d1a")
    ax.axis("off")

    # Build route edge and node sets (index 0 = best route)
    route_edge_sets = []
    route_node_sets = []
    for score, path in top_paths[:3]:
        route_edge_sets.append(set(zip(path[:-1], path[1:])))
        route_node_sets.append(set(path))

    # ── draw all background edges (dim, thin)
    for u, v in G.edges():
        if u not in pos or v not in pos: continue
        x0, y0 = pos[u]; x1, y1 = pos[v]
        ax.annotate("", xy=(x1, y1), xytext=(x0, y0),
                    arrowprops=dict(arrowstyle="-|>", color="#2a2a4a",
                                   lw=1.2, mutation_scale=12))

    # ── draw route edges (rank 2 first, rank 0 last so best is on top)
    perp_offsets = [0.0, 0.12, -0.12]  # slight perpendicular spread to avoid overlap
    for rank in reversed(range(len(route_edge_sets))):
        edge_col = ROUTE_COLOURS[rank][0]
        off = perp_offsets[rank]
        for u, v in route_edge_sets[rank]:
            if u not in pos or v not in pos: continue
            x0, y0 = pos[u]; x1, y1 = pos[v]
            dx, dy = x1 - x0, y1 - y0
            L = (dx*dx + dy*dy) ** 0.5 or 1.0
            ox, oy = -dy / L * off, dx / L * off
            ax.annotate("", xy=(x1+ox, y1+oy), xytext=(x0+ox, y0+oy),
                        arrowprops=dict(arrowstyle="-|>", color=edge_col,
                                       lw=3.5, mutation_scale=20))

    # ── draw nodes
    TYPE_ABBREV = {
        "monster":   "MON", "elite":    "ELI",  "rest_site": "REST",
        "shop":      "SHO", "treasure": "TRE",  "unknown":   "UNK",
        "boss":      "BOSS","event":    "EVT",
    }
    for nid in G.nodes():
        x, y  = pos[nid]
        nt    = G.nodes[nid]["node_type"]
        base  = NODE_COLOURS.get(nt, "#95a5a6")

        # border: use the highest-rank route colour this node belongs to
        border_col, border_w = "#cccccc", 0.8
        for rank, nset in enumerate(route_node_sets):
            if nid in nset:
                border_col = ROUTE_COLOURS[rank][0]
                border_w   = 3.5
                break

        ax.scatter(x, y, s=500, c=base, zorder=4,
                   edgecolors=border_col, linewidths=border_w)

        abbrev = TYPE_ABBREV.get(nt, nt[:3].upper())
        ax.text(x, y + 0.22, abbrev, ha="center", va="bottom",
                fontsize=6.5, color="white", fontweight="bold", zorder=5,
                path_effects=[pe.withStroke(linewidth=2.5, foreground="#000000")])
        row_c = G.nodes[nid]["row"]; col_c = G.nodes[nid]["col"]
        ax.text(x, y - 0.25, f"r{row_c}c{col_c}", ha="center", va="top",
                fontsize=4.5, color="#888899", zorder=5)

    # ── row labels on left margin (row 0 at top, boss at bottom)
    for row in range(max_row + 1):
        ax.text(-0.5, row * Y_SCALE, f"Row {row:2d}",
                ha="right", va="center", fontsize=7, color="#444466")

    # ── legend
    legend_handles = []
    for nt, col in NODE_COLOURS.items():
        abbrev = TYPE_ABBREV.get(nt, nt)
        legend_handles.append(mpatches.Patch(color=col, label=abbrev))

    legend_handles.append(Line2D([0],[0], color="none", label=""))
    rank_labels = ["#1 Best", "#2 Second", "#3 Third"]
    colour_names = ["Red", "Green", "Blue"]
    for rank, (edge_col, _) in enumerate(ROUTE_COLOURS[:len(top_paths)]):
        score = top_paths[rank][0]
        label = f"{rank_labels[rank]} ({colour_names[rank]})  score={score:.0f}"
        legend_handles.append(Line2D([0],[0], color=edge_col, lw=3, label=label))

    ax.legend(handles=legend_handles, loc="lower left", fontsize=8,
              framealpha=0.35, labelcolor="white",
              facecolor="#111122", edgecolor="#333355")

    ax.set_title(f"Slay the Spire 2  —  Act {graph.act_index} ({graph.act_id})",
                 color="white", fontsize=15, pad=16)

    plt.tight_layout()
    if out_path:
        plt.savefig(str(out_path), dpi=150, bbox_inches="tight",
                    facecolor=fig.get_facecolor())
        print(f"  Map image -> {out_path}")
        plt.close()
    else:
        plt.show()

# ---------------------------------------------------------------------------
# Inspect mode
# ---------------------------------------------------------------------------
def inspect(save_path: Path) -> None:
    save = json.loads(save_path.read_bytes())
    print(f"\n=== INSPECTOR: {save_path.name} ===\n")
    for k, v in save.items():
        t = type(v).__name__
        if isinstance(v, list): t += f"[{len(v)}]"
        elif isinstance(v, dict): t += f"{{{len(v)} keys}}"
        print(f"  {k!r:40s}: {t:20s} = {repr(v)[:60]}")
    acts = save.get("acts", [])
    for i, act in enumerate(acts):
        sm = act.get("saved_map", {})
        pts = sm.get("points", [])
        print(f"\n  Act {i} ({act.get('id', '?')}): {len(pts)} points, boss={sm.get('boss', {}).get('type')}")
    print(f"\n  visited_map_coords: {save.get('visited_map_coords', [])}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main():
    argv = sys.argv[1:]
    inspect_mode = "--inspect" in argv
    viz_mode     = "--viz"     in argv
    no_gui       = "--no-gui"  in argv
    multiplayer_mode = "--mp"  in argv
    act_filter   = None

    if "--act" in argv:
        idx = argv.index("--act")
        try: act_filter = int(argv[idx + 1])
        except (IndexError, ValueError): pass

    mp = False
    if multiplayer_mode:
        mp = True

    flags = {"--inspect", "--viz", "--no-gui", "--act"}
    pos_args = []
    skip_next = False
    for i, a in enumerate(argv):
        if skip_next:
            skip_next = False; continue
        if a == "--act":
            skip_next = True; continue
        if a.startswith("--"):
            continue
        pos_args.append(a)

    if pos_args:
        save_path = Path(pos_args[0])
    else:
        save_path = find_save_file(mp)
        if save_path is None:
            if multiplayer_mode:
                print("Could not auto-detect current_run_mp.save\n"
                    "Usage: python sts2_map_reader.py [path] [--act N] [--inspect] [--viz] [--no-gui]")
                sys.exit(1)
            else:
                print("Could not auto-detect current_run.save\n"
                    "Usage: python sts2_map_reader.py [path] [--act N] [--inspect] [--viz] [--no-gui]")
                sys.exit(1)
        print(f"Auto-detected: {save_path}")

    if not save_path.exists():
        print(f"File not found: {save_path}"); sys.exit(1)

    if inspect_mode:
        inspect(save_path); sys.exit(0)

    # ── weight dialog ────────────────────────────────────────────────────────
    if no_gui:
        weights = dict(DEFAULT_WEIGHTS)
        print("Using default weights:", {k: v for k, v in weights.items() if k != "boss"})
    else:
        weights = ask_weights()
        print("Weights applied:", {k: v for k, v in weights.items() if k != "boss"})

    # ── parse ────────────────────────────────────────────────────────────────
    graphs, _ = parse_save(save_path)
    if not graphs:
        print("[!] No act maps found. Try --inspect.")
        sys.exit(1)

    target_graphs = ([graphs[act_filter]]
                     if act_filter is not None and act_filter < len(graphs)
                     else graphs)

    out_dir = Path(".").resolve()
    for graph in target_graphs:
        top_paths = find_best_paths(graph, weights)
        best_ids  = set(top_paths[0][1]) if top_paths else set()

        render_grid(graph, best_path_ids=best_ids)
        render_best_paths(top_paths, graph, weights, top_n=3)
        render_adjacency(graph)
        render_summary(graph)

        stem = f"act{graph.act_index}"
        export_edge_list(graph, out_dir / f"{stem}_edges.tsv")
        export_node_list(graph, out_dir / f"{stem}_nodes.tsv")

        img_path = out_dir / f"{stem}_map.png"
        plot_map(graph, top_paths, out_path=img_path)
        if viz_mode:
            plot_map(graph, top_paths, out_path=None)

    print(f"\nDone. Processed {len(target_graphs)} act(s).")


if __name__ == "__main__":
    main()
