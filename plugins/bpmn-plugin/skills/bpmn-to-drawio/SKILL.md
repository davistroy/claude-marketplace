---
name: bpmn-to-drawio
description: >
  Convert BPMN 2.0 XML files into Draw.io native format (.drawio) using the
  bpmn2drawio Python tool. Renders properly in Draw.io Desktop or web applications.
  Use this skill when a user wants to visualize a BPMN process in Draw.io, convert
  BPMN to editable diagrams, or create Draw.io files from process definitions.
  Triggers on: "convert BPMN to Draw.io", "create drawio from BPMN", "visualize
  BPMN in Draw.io". Do NOT use for creating new BPMN from a process description or
  markdown doc — use bpmn-generator for that.
argument-hint: "<bpmn-file-path>"
allowed-tools: Read, Write, Bash, Glob, Grep
---

# BPMN to Draw.io Converter

## Overview

This skill converts BPMN 2.0 XML files into Draw.io native format (.drawio) using the `bpmn2drawio` Python tool. The tool provides:

- Automatic Graphviz-based layout for files without DI coordinates
- Four built-in themes with custom YAML branding support
- Visual markers for gateways (X, +, O) and task/event icons
- Complete swimlane support with proper hierarchy
- Model validation with error recovery

## Conversion Workflow

Follow these steps in order. The workflow automatically handles dependency installation.

### Step 1: Set Up Tool Path

The tool is bundled in this plugin's `tools/bpmn2drawio/` directory. Find it from this skill's own directory, never by searching the home directory: put the base directory the loader printed for this skill (the "Base directory for this skill" line above this text) in place of `<skill dir>`:

```bash
SKILL_DIR="<skill dir>"
[ -f "$SKILL_DIR/SKILL.md" ] || SKILL_DIR="${CLAUDE_PLUGIN_ROOT:+$CLAUDE_PLUGIN_ROOT/skills/bpmn-to-drawio}"
[ -n "$SKILL_DIR" ] && [ -f "$SKILL_DIR/SKILL.md" ] || { echo "cannot find this skill's directory: stop"; exit 1; }
TOOL="$(cd "$SKILL_DIR/../.." && pwd -P)/tools/bpmn2drawio/run.py"
test -f "$TOOL" || { echo "bpmn2drawio tool not found: stop"; exit 1; }
printf 'TOOL=%s\n' "$TOOL"
```

Shell state does not persist between Bash calls: write the printed path literally wherever this file writes `$TOOL`. **Always run the tool as `python -I -S "$TOOL" ...`** (ADR-0013). Python's `-m` and `-c` modes put the current directory first on the import path, so a `json.py` or `bpmn2drawio/` in the working directory would run instead of the tool. `run.py` refuses an interpreter that belongs to the directory tree being worked on (a repo's `.venv`), and only then loads site-packages for lxml, networkx and PyYAML.

### Step 2: Check and Install Python Dependencies

Check for required Python packages and install any that are missing:

```bash
python -I -S "$TOOL" --check-deps
```

It prints `{"required": {"lxml": ..., "networkx": ..., "yaml": ...}, "optional": {"pygraphviz": ...}}`. The launcher checks the interpreter first and only then loads site-packages, so a repository's own `.venv` cannot run code during the check. A plain import one-liner (Python's `-c` mode, even with `-I`) loads site-packages, and any `.pth` file in them, before anything is checked: never check dependencies that way. Exit 0 means every required module imports, 3 means one is missing. **Exit 2 means stop.** The launcher refused this interpreter (it belongs to the directory tree being worked on). Show its stderr to the user and tell them to deactivate that virtual environment or run with a python3 installed outside the tree; do not run `pip` or any other Python from that interpreter. **Only after exit 3**, install the missing packages with the same interpreter that was checked: `python -I -m pip install <packages>`. `-I` hides the user site, so a package installed with `pip install --user` reads as missing: install into the interpreter's own site-packages instead (`yaml` is the `pyyaml` package).

**If any required module is `false` (exit 3), ask the user:**
> "The following Python packages are missing: [list]. Install them now with `python -I -m pip install [packages]`?"

If user approves:
```bash
python -I -m pip install lxml networkx pyyaml
```

**Note:** `pygraphviz` is handled separately in Step 3 because it requires Graphviz.

### Step 3: Check Graphviz and pygraphviz

The tool's default `--layout auto` resolves to `preserve` — using the file's own BPMN DI coordinates — only when every element in the file already has a position, and falls back to Graphviz-based layout otherwise. Graphviz is therefore not required for files with complete DI coordinates, but you can't know in advance which files those are, so check availability up front:

```bash
# Check for Graphviz
dot -V 2>/dev/null && echo "Graphviz: OK" || echo "Graphviz: MISSING"
```

**If Graphviz is missing**, display this standardized error:

```text
Error: Required dependency 'graphviz' not found

/bpmn-to-drawio requires Graphviz when a BPMN file's DI coordinates are
missing or incomplete (the default --layout auto falls back to Graphviz
in that case).

Installation instructions:
  Windows: choco install graphviz
  macOS:   brew install graphviz
  Linux:   sudo apt install graphviz libgraphviz-dev

After installing Graphviz, also install the Python bindings:
  python -I -m pip install pygraphviz

After installing, run the command again.

Note: If your BPMN file already has COMPLETE layout coordinates (every
element positioned), --layout auto will use them and Graphviz is not
needed. Do not force --layout=preserve as a workaround unless you have
verified the file's DI is complete — on a partially-positioned file it
strands the unpositioned elements at (0,0) instead of laying them out.
```

**If user wants to install Graphviz**, guide them through:

```bash
# Detect OS and install
if [[ "$OSTYPE" == "linux-gnu"* ]]; then
    sudo apt-get update && sudo apt-get install -y graphviz libgraphviz-dev
elif [[ "$OSTYPE" == "darwin"* ]]; then
    brew install graphviz
elif [[ "$OSTYPE" == "msys" ]] || [[ "$OSTYPE" == "cygwin" ]] || [[ -n "$WINDIR" ]]; then
    choco install graphviz -y
fi
```

**After Graphviz is installed, install pygraphviz:**
```bash
python -I -m pip install pygraphviz
```

### Step 4: Analyze Source BPMN

Check for structural complexity — used later to populate the conversion summary:
- `<bpmn:participant>` - Multiple pools
- `<bpmn:lane>` - Swimlanes present

The tool's `--layout auto` (the default; see Step 5) inspects the parsed model and resolves the layout mode itself. Do not grep the file for DI coordinates here to pre-select a `--layout` flag — that duplicates a decision the tool already makes correctly.

### Step 5: Run Conversion

**Default (`--layout auto`) — let the tool decide:**
```bash
python -I -S "$TOOL" input.bpmn output.drawio
```
This is the recommended invocation for nearly all conversions. `auto` is the default when `--layout` is omitted; the tool inspects the parsed model and resolves `preserve` or `graphviz` itself — no pre-check of the file's DI content required.

**Explicit override — only after verifying the file's DI is complete:**
```bash
python -I -S "$TOOL" input.bpmn output.drawio --layout=preserve
```
Forcing `preserve` on a file whose DI is missing or incomplete strands the unpositioned elements at (0,0). Prefer the default `auto` unless you have specifically verified every element already has a position.

**Explicit override — force Graphviz even if DI coordinates exist:**
```bash
python -I -S "$TOOL" input.bpmn output.drawio --layout=graphviz
```

**With theme:**
```bash
python -I -S "$TOOL" input.bpmn output.drawio --theme=blueprint
```

**Verbose output for debugging:**
```bash
python -I -S "$TOOL" input.bpmn output.drawio --verbose
```

### Step 6: Validate Output

Verify the conversion succeeded:

```bash
# Check file was created and has content
ls -la output.drawio
head -30 output.drawio
```

---

## CLI Reference

Full command syntax, arguments, `--theme`/`--layout`/`--direction`/etc. options, and direction values — see `../references/bpmn2drawio-reference.md#cli-reference`.

---

## Themes

Built-in theme options (`default`, `blueprint`, `monochrome`, `high_contrast`) and custom YAML brand configuration (event/task/gateway/swimlane colors, lane-color pattern matching) — see `../references/bpmn2drawio-reference.md#themes`.

---

## Dependencies

Dependencies are checked and installed automatically during the conversion workflow (Steps 2-3).

### Python Packages
- `lxml` - XML parsing
- `networkx` - Graph algorithms
- `pyyaml` - YAML configuration parsing
- `pygraphviz` - Graphviz Python bindings (requires Graphviz)

### System Dependencies
- **Graphviz** - Required for automatic layout generation
  - Not required when the file has complete DI coordinates — the default `--layout auto` resolves to `preserve` automatically in that case

### Manual Installation (if needed)

**Python packages:**
```bash
python -I -m pip install lxml networkx pyyaml pygraphviz
```

**Graphviz:**
- Ubuntu/Debian: `sudo apt-get install graphviz libgraphviz-dev`
- macOS: `brew install graphviz`
- Windows: `choco install graphviz`

---

## Python API

For programmatic use within scripts (`Converter`, `parse_bpmn`, `validate_model`) — see `../references/bpmn2drawio-reference.md#python-api`.

---

## Supported BPMN Elements

Full tables of supported Events, Activities, Gateways, Flows, and Containers (pools/lanes) — see `../references/bpmn2drawio-reference.md#supported-bpmn-elements`.

---

## Troubleshooting

### Common Issues

| Issue | Cause | Solution |
|-------|-------|----------|
| `ModuleNotFoundError: bpmn2drawio` | Tool started some other way than its launcher | Run `python -I -S "$TOOL" ...` with the `run.py` path from Step 1 |
| `bpmn2drawio refuses to run: ...` (exit 2) | The active Python belongs to the directory tree being worked on (a repo's or archive's venv) | Stop; do not run pip with it. Deactivate it and use a Python installed outside the repo |
| `ModuleNotFoundError: lxml` | Missing dependency, or installed with `pip install --user` (hidden under `-I`) | Run `python -I -m pip install lxml` (the checked interpreter's own site-packages) |
| `ModuleNotFoundError: pygraphviz` | Graphviz not installed | Install Graphviz first, then `python -I -m pip install pygraphviz` |
| Empty output file | Invalid BPMN input | Check BPMN file validity |
| Elements overlapping / stranded at (0,0) | `--layout=preserve` forced on a file with incomplete DI | Don't force `--layout=preserve` — use the default `--layout auto`, which already falls back to Graphviz for incomplete DI |
| Wrong flow direction | Default is LR | Use `--direction=TB` for vertical |

### Validation Errors

If the tool reports validation warnings:

```bash
# Run with verbose to see details
bpmn2drawio input.bpmn output.drawio --verbose
```

Common validation issues:
- **Orphan elements**: Tasks not connected to flows
- **Missing end events**: Process has no termination
- **Dangling sequence flows**: Flow references non-existent element

The tool attempts recovery for most issues but warnings indicate potential problems.

### Manual Inspection

If output doesn't render correctly in Draw.io:

1. Open the .drawio file in a text editor
2. Check for `<mxCell>` elements with valid geometry
3. Verify cross-lane edges have `parent="1"`
4. Check that all referenced IDs exist

---

## Output Format

### Conversion Summary

After successful conversion, report:

```markdown
## Draw.io Conversion Summary

**Source File:** input.bpmn
**Output File:** output.drawio
**Theme:** default
**Layout:** graphviz
**Direction:** LR

### Elements Converted:
- Pools: X
- Lanes: X
- Tasks: X
- Gateways: X
- Events: X
- Sequence Flows: X
- Message Flows: X

### Validation:
✓ All elements converted successfully
✓ No orphan elements detected
✓ All flows connected

### Next Steps:
- Open output.drawio in Draw.io Desktop or diagrams.net
- Verify visual layout matches expectations
- Adjust element positions if needed
```

---

## Fallback: Manual Conversion

If the `bpmn2drawio` tool is unavailable and cannot be installed, fall back to manual conversion using the reference documents:

1. **Conversion Standard**: `../references/BPMN-to-DrawIO-Conversion-Standard.md`
2. **Element Styles**: `../templates/element-styles.yaml`
3. **Draw.io Skeleton**: `../templates/drawio-skeleton.xml`

### Manual Conversion Steps

1. Parse BPMN XML to extract elements, flows, and DI coordinates
2. Build coordinate registry for all elements
3. Generate Draw.io XML structure
4. Create pool and lane hierarchy
5. Place elements within lanes
6. Generate edges (intra-lane with relative coords, cross-lane with absolute)
7. Write output file

**Critical Rules for Manual Conversion:**
- Cross-lane edges MUST have `parent="1"` with absolute `mxPoint` coordinates
- Lane positions are relative to their parent pool
- Element positions are relative to their parent lane
- Always calculate absolute coordinates for cross-lane edge routing

---

## Performance

| BPMN Size | Elements | Expected Duration | Notes |
|-----------|----------|-------------------|-------|
| Small | 5-15 | Under 10 seconds | Simple processes, single pool |
| Medium | 15-50 | 10-30 seconds | Multiple lanes, moderate gateways |
| Large | 50-100 | 30-90 seconds | Multiple pools, complex routing |
| Very large | 100+ | 1-3 minutes | Graphviz layout dominates at scale |

Duration is dominated by Graphviz layout computation for files whose DI coordinates are missing or incomplete. When a file's DI coordinates are complete, the default `--layout auto` resolves to `preserve` automatically and conversion finishes in under 5 seconds regardless of size — no flag needed. Do not force `--layout=preserve` on a file with incomplete DI as a speed optimization: unpositioned elements are stranded at (0,0) instead of being laid out. Dependency installation (first run only) may add 30-60 seconds.

## References

- **Bundled Tool**: `../tools/bpmn2drawio/` (source code included in this plugin)
- **Original Repository**: https://github.com/davistroy/bpmn/tree/main/bpmn2drawio
- **Conversion Standard**: `../references/BPMN-to-DrawIO-Conversion-Standard.md`
- **Element Styles**: `../templates/element-styles.yaml`
- **Draw.io Skeleton**: `../templates/drawio-skeleton.xml`
- **Example Files**: `../examples/`
