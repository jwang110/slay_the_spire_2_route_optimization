# slay_the_spire_2_route_optimization
# STS2 Map Reader

A command-line tool that reads a **Slay the Spire 2** save file and parses each act's map as a directed node graph. It scores and ranks every possible path through the map based on your node-type preferences, then renders the results in the terminal and exports them as image and data files.

---

## Requirements

**Python 3.8+** is required. The core features need no third-party packages (tkinter ships with the standard library on Windows). Optional features require:

| Feature | Package |
|---|---|
| Map image export (`--viz`, PNG output) | `matplotlib`, `networkx` |

Install optional dependencies:

```bash
pip install matplotlib networkx
```

---

## Save File Location

The script auto-detects your save file. It searches the following locations:

**Windows (singleplayer):**
```
%APPDATA%\SlayTheSpire2\steam\<STEAM_ID>\profile1\saves\current_run.save
```

**Windows (multiplayer, `--mp`):**
```
%APPDATA%\SlayTheSpire2\steam\<STEAM_ID>\profile1\saves\current_run_mp.save
```

**Linux (via Steam Proton):**
```
~/.local/share/Steam/steamapps/compatdata/2868840/pfx/.../SlayTheSpire2/steam/
```

If multiple save files are found, the most recently modified one is used. If auto-detection fails, you can pass the path explicitly.

---

## Usage

```bash
# Auto-detect the save file and process all acts
python sts2_map_reader.py

# Provide an explicit path to the save file
python sts2_map_reader.py path/to/current_run.save

# Process only one act (0-indexed)
python sts2_map_reader.py --act 1

# Dump the raw JSON structure of the save file (debugging)
python sts2_map_reader.py --inspect

# Also open an interactive matplotlib window after saving the PNG
python sts2_map_reader.py --viz

# Skip the weight dialog and use default weights
python sts2_map_reader.py --no-gui

# Read the multiplayer save file instead
python sts2_map_reader.py --mp
```

All flags can be combined freely:

```bash
python sts2_map_reader.py --act 0 --viz --no-gui
python sts2_map_reader.py path/to/current_run.save --act 2 --no-gui
```

---

## Path Weights

When the script runs (without `--no-gui`), a small **tkinter dialog** appears asking you to assign a desirability score to each node type. Higher weight = more desirable.

### Default weights

| Node Type | Default Weight | Notes |
|---|---|---|
| ⚔️ Monster | 10 | Low — standard fight |
| 🌀 Unknown | 40 | High — flexible, often good events |
| 💀 Elite | 5 | Low — risky fight |
| 🔥 Rest Site | 45 | Highest — heal or upgrade |
| 🛍️ Shop | 35 | High — economy |
| 👑 Boss | 0 | Fixed — not user-configurable |
| 💎 Treasure | 0 | Fixed — always collected regardless |

The dialog accepts `Enter` to apply or `Escape` to cancel (falls back to defaults). Use `--no-gui` to skip it entirely and run with defaults.

---

## Output

For each act processed, the script produces the following:

### Terminal output

- **Grid view** — a row-by-row ASCII grid of the map with markers:
  - `▶` current node
  - `·` already visited
  - `★` on the best recommended path
- **Adjacency list** — every node with its outgoing edges
- **Top 3 paths** — ranked by total weight score, shown as node sequences
- **Summary** — node type counts, entry/leaf counts, visited count

### Files (written to the working directory)

| File | Contents |
|---|---|
| `act<N>_map.png` | Full map image with top-3 routes highlighted (red / green / blue) |
| `act<N>_edges.tsv` | Tab-separated edge list: `source_id`, `target_id`, `source_type`, `target_type`, `source_visited` |
| `act<N>_nodes.tsv` | Tab-separated node list: `node_id`, `row`, `col`, `type`, `visited`, `can_modify`, `children` |

The PNG is always saved. Pass `--viz` if you also want the interactive matplotlib window to pop up.

---

## How Path Scoring Works

The script performs a **DFS** from every root node (row 0) to every leaf node (row before boss). Each complete root-to-leaf path receives a total score equal to the sum of weights of the node types along it.

Paths are grouped by score. From each score tier, one path is selected at random (so ties are broken non-deterministically). The top 3 distinct score tiers are returned and displayed.

---

## Node ID Format

Nodes are identified internally as `{row}_{col}` (e.g., `3_2` = row 3, column 2). This format is used in the TSV exports and in the adjacency list output.

---

## Schema Notes

Confirmed against **schema version 14** of the STS2 save format:

```
acts[i].saved_map.points   → list of map nodes
acts[i].saved_map.boss     → boss node (appended separately)
visited_map_coords          → top-level list of {col, row} dicts

Each node:
  coord        : {col, row}
  type         : "monster" | "elite" | "rest_site" | "shop" |
                 "treasure" | "event" | "unknown" | "boss"
  children     : [{col, row}, ...]
  can_modify   : bool (optional)
```

Use `--inspect` to dump the raw structure of any save file if the schema has changed in a newer version.
