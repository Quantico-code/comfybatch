# comfybatch

Batch image generation through a local ComfyUI server.

ComfyUI is a graph editor. One prompt at a time is fine for play, but forty
product shots is forty rounds of typing and saving. This tool takes a CSV and
an API workflow, fills in each row, queues it, and saves the images.

## Contents

- [The problem](#the-problem)
- [Requirements](#requirements)
- [Install](#install)
- [The macOS app](#the-macos-app)
- [Quick start](#quick-start)
- [Examples](#examples)
- [Options](#options)
- [How it works](#how-it-works)
- [Limits](#limits)
- [Troubleshooting](#troubleshooting)
- [Tests](#tests)
- [Project layout](#project-layout)
- [Licence](#licence)
- [Credits](#credits)

## The problem

ComfyUI keeps its graph in a browser tab. The queue is built for one person
clicking Run. When you have a list of prompts, you end up editing the same text
box, changing the seed, and downloading files by hand.

The ComfyUI HTTP API is small and stable: post a workflow, poll for history,
download the images. `comfybatch` is a thin client for that API with a CSV in
front. It does not replace ComfyUI and it does not need a browser.

## Requirements

- Python 3.9 or newer. No packages to install.
- A running ComfyUI server, by default at `http://127.0.0.1:8188`.
- A workflow saved in **API format**: in ComfyUI, enable dev mode and use
  **Save (API Format)**. The normal Save writes the UI format, which this tool
  cannot read.
- A CSV with a `prompt` column.

## Install

**1. Clone and run:**

```bash
git clone https://github.com/Quantico-code/comfybatch
cd comfybatch
python3 comfybatch.py --help
```

**2. One file, no install:**

```bash
curl -fsSL https://raw.githubusercontent.com/Quantico-code/comfybatch/main/comfybatch.py -o comfybatch.py
python3 comfybatch.py prompts.csv --workflow workflow_api.json --dry-run
```

**3. Install as a command:**

```bash
pipx install git+https://github.com/Quantico-code/comfybatch
comfybatch prompts.csv --workflow workflow_api.json
```

## The macOS app

```bash
./make-app.sh
open ComfyBatch.app
```

The app opens a Terminal window in this folder and runs the tool with no
arguments. If `prompts.csv` and `workflow_api.json` are both here, it runs
them. Otherwise it prints the three steps to get started.

Drag the app to `/Applications` to keep it. The app stores the absolute path of
this folder, so run `./make-app.sh` again if you move the folder.

## Quick start

```bash
cp examples/prompts.csv prompts.csv
cp examples/workflow_api.json workflow_api.json
python3 comfybatch.py prompts.csv --workflow workflow_api.json --dry-run
```

Happy with the patched workflow? Drop `--dry-run` and run it again.

## Examples

**Two prompts, default settings:**

```bash
python3 comfybatch.py examples/prompts.csv \
    --workflow examples/workflow_api.json
```

**See the patch without sending it:**

```bash
python3 comfybatch.py examples/prompts.csv \
    --workflow examples/workflow_api.json --dry-run
```

Real output, first lines (the rest is the workflow):

```
# row 0: a wooden chair on a white background
#   seed 12, steps 24, 768x768
{
  "3": {
    "class_type": "KSampler",
    "inputs": {
      "cfg": 7,
      "denoise": 1,
      "latent_image": [
        "5",
        0
      ],
      "model": [
        "4",
        0
      ],
      "negative": [
        "7",
...
```

**A run against a real server:**

```
0   done  0-1.png, 0-2.png
1   done  1-1.png

2 rows: 2 done
```

**With no arguments and no example files:**

```
comfybatch: batch images through a local ComfyUI.

1. In ComfyUI, turn on dev mode and use Save (API Format).
2. Write prompts.csv with a prompt column.
3. Run:
   comfybatch prompts.csv --workflow workflow_api.json
```

## Options

| Flag | Default | Meaning |
|---|---|---|
| `prompts` | `prompts.csv` | CSV with a `prompt` column |
| `--workflow PATH` | `workflow_api.json` | API-format workflow |
| `--url URL` | `http://127.0.0.1:8188` | ComfyUI base URL |
| `--out DIR` | `images` | folder for saved images |
| `--state PATH` | `state.json` | resume file |
| `--positive-node ID` | first CLIP node | node for the prompt |
| `--negative-node ID` | second CLIP node | node for the negative |
| `--timeout N` | `300` | seconds to wait per image |
| `--poll N` | `1` | seconds between history checks |
| `--dry-run` | off | print the patched workflow |
| `--json` | off | print a JSON summary |

CSV columns: `prompt` (required), `negative`, `seed`, `steps`, `width`,
`height`. Missing values default to an empty negative, seed 0, 20 steps and
512 by 512.

## How it works

1. The CSV is read with `csv.DictReader`. Blank prompt rows are skipped. A
   number that is not a whole number stops the run with exit code 2.
2. The workflow JSON is loaded as a dictionary of node id to node.
3. For each row, a deep copy is patched. The first two `CLIPTextEncode` nodes
   in file order become positive and negative, unless `--positive-node` or
   `--negative-node` says otherwise. Every `KSampler` gets the seed and steps.
   Every `EmptyLatentImage` gets the width and height.
4. The patched workflow is posted to `/prompt` with a client id. ComfyUI
   answers with a prompt id.
5. The tool polls `/history/<id>` until the entry has outputs. A status of
   `error` stops that row.
6. Each output image is downloaded from `/view` and saved as
   `<row>-<n>.png`, so row 3 gives `3-1.png`, `3-2.png` and so on.
7. The state file records the row index and a short hash of the prompt. Change
   the prompt and the row runs again. Keep it and the row is skipped.

## Limits

- It reads the API format only. A UI-format workflow has a `nodes` list and
  will not patch.
- It patches `CLIPTextEncode`, `KSampler` and `EmptyLatentImage`. A workflow
  that uses `KSamplerAdvanced`, `CLIPTextEncodeSDXL` or a custom sampler node
  needs a small change to `patch_workflow`.
- It does not patch LoRA, ControlNet or image inputs. Use the same values for
  every row, or make one workflow per set.
- The default seed is 0 for every row. Set a seed column when you want
  different images from the same prompt.

## Troubleshooting

**`cannot reach ComfyUI at ...`** - Start ComfyUI first. The default port is
8188. If you changed it, pass `--url`.

**`ComfyUI rejected the workflow`** - The server prints the node errors in the
answer, and the tool shows the first 300 characters. The usual cause is a
missing checkpoint name or a node that is not installed.

**Nothing is patched.** Check the class types in your workflow JSON. A custom
node with a different name is not touched. Use `--positive-node` and
`--negative-node` to be sure.

**The run finishes but there are no images.** The workflow needs a `SaveImage`
node. A preview node does not write a file.

**It times out.** A 1024 by 1024 image with many steps can take minutes. Raise
`--timeout`. The prompt stays in the ComfyUI queue.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

20 tests. They use a fake ComfyUI server on `127.0.0.1`, so no network is used
and no image is generated.

## Project layout

```
comfybatch/
  comfybatch.py                  the whole tool
  examples/prompts.csv           two sample prompts
  examples/workflow_api.json     a small API workflow
  make-app.sh                    builds ComfyBatch.app
  assets/icon.png                the app icon
  tests/test_comfybatch.py
  README.md
  LICENSE
  pyproject.toml
```

## Licence

The No-Selling Licence v1.0. Copyright (c) 2026 Quanti. Founded by Lucas Owen.
Free to use, not free to sell. See `LICENSE`.
Commercial use needs a written licence and the credit terms in section 4.

## Credits

- Python standard library only. No runtime dependencies.
- [ComfyUI](https://github.com/comfyanonymous/ComfyUI) (GPL-3.0) is the server
  this tool talks to. It is not included.
- The example workflow is a small text-to-image graph for ComfyUI.

This tool is not affiliated with the ComfyUI authors.
