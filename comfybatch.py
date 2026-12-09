#!/usr/bin/env python3
"""comfybatch - batch image generation through a local ComfyUI server.

Reads a CSV of prompts, patches a ComfyUI API workflow for each row, queues
it, waits for the result and saves the images. Resumes where it stopped.
"""

from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Dict, List, Optional, Sequence

DEFAULT_URL = "http://127.0.0.1:8188"
DEFAULT_OUT = "images"
DEFAULT_STATE = "state.json"
DEFAULT_STEPS = 20
DEFAULT_SIZE = 512
DEFAULT_TIMEOUT = 300
DEFAULT_POLL = 1.0


class UsageError(Exception):
    """A problem with the input or the environment, not a bug."""


class ComfyError(Exception):
    """The server said no, or did not answer."""


# --------------------------------------------------------------------------
# Input
# --------------------------------------------------------------------------

def load_rows(path: str) -> List[Dict[str, object]]:
    """Read prompts.csv. Only 'prompt' is required; the rest have defaults."""
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            if not reader.fieldnames or "prompt" not in [
                    h.strip().lower() for h in reader.fieldnames]:
                raise UsageError("%s needs a 'prompt' column" % path)
            rows: List[Dict[str, object]] = []
            for line_no, raw in enumerate(reader, 2):
                row = {(k or "").strip().lower(): (v or "").strip()
                       for k, v in raw.items()}
                prompt = row.get("prompt", "")
                if not prompt:
                    continue
                rows.append({
                    "prompt": prompt,
                    "negative": row.get("negative", ""),
                    "seed": _int(row.get("seed"), 0, line_no, "seed"),
                    "steps": _int(row.get("steps"), DEFAULT_STEPS, line_no, "steps"),
                    "width": _int(row.get("width"), DEFAULT_SIZE, line_no, "width"),
                    "height": _int(row.get("height"), DEFAULT_SIZE, line_no, "height"),
                })
    except OSError as e:
        raise UsageError("cannot read %s: %s" % (path, e))
    if not rows:
        raise UsageError("%s has no prompt rows" % path)
    return rows


def _int(value: object, default: int, line_no: int, field: str) -> int:
    if value is None or str(value).strip() == "":
        return default
    try:
        return int(str(value).strip())
    except ValueError:
        raise UsageError("line %d: %s is not a whole number" % (line_no, field))


def load_workflow(path: str) -> Dict[str, object]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except OSError as e:
        raise UsageError("cannot read %s: %s" % (path, e))
    except ValueError as e:
        raise UsageError("%s is not valid JSON: %s" % (path, e))
    if not isinstance(data, dict) or not data:
        raise UsageError("%s is not a ComfyUI API workflow" % path)
    return data


# --------------------------------------------------------------------------
# Workflow patching
# --------------------------------------------------------------------------

def _nodes(workflow: Dict[str, object]) -> Dict[str, Dict[str, object]]:
    return {k: v for k, v in workflow.items() if isinstance(v, dict)}


def patch_workflow(workflow: Dict[str, object], row: Dict[str, object],
                   positive_node: Optional[str] = None,
                   negative_node: Optional[str] = None) -> Dict[str, object]:
    """Return a copy of the workflow with this row's values filled in."""
    wf = copy.deepcopy(workflow)
    nodes = _nodes(wf)

    clips = [nid for nid, node in nodes.items()
             if node.get("class_type") == "CLIPTextEncode"]
    pos = positive_node or (clips[0] if clips else None)
    neg = negative_node or (clips[1] if len(clips) > 1 else None)

    if pos and pos in nodes:
        nodes[pos].setdefault("inputs", {})["text"] = row["prompt"]
    if neg and neg in nodes:
        nodes[neg].setdefault("inputs", {})["text"] = row["negative"]

    for node in nodes.values():
        kind = node.get("class_type")
        inputs = node.setdefault("inputs", {})
        if kind == "KSampler":
            inputs["seed"] = row["seed"]
            inputs["steps"] = row["steps"]
        elif kind == "EmptyLatentImage":
            inputs["width"] = row["width"]
            inputs["height"] = row["height"]
    return wf


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

def _get_json(url: str, timeout: float) -> Dict[str, object]:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def queue_prompt(url: str, workflow: Dict[str, object], client_id: str,
                 timeout: float = 30) -> str:
    """POST a workflow to /prompt and return the prompt id."""
    body = json.dumps({"prompt": workflow, "client_id": client_id}).encode("utf-8")
    req = urllib.request.Request(
        url.rstrip("/") + "/prompt", data=body,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise ComfyError("ComfyUI rejected the workflow: %s" % detail)
    except (urllib.error.URLError, OSError) as e:
        raise ComfyError("cannot reach ComfyUI at %s: %s" % (url, e))
    except ValueError as e:
        raise ComfyError("ComfyUI sent a bad answer: %s" % e)
    if not isinstance(data, dict) or "prompt_id" not in data:
        raise ComfyError("ComfyUI answered without a prompt_id: %s" % str(data)[:200])
    return str(data["prompt_id"])


def wait_history(url: str, prompt_id: str, timeout: float = DEFAULT_TIMEOUT,
                 poll: float = DEFAULT_POLL) -> Dict[str, object]:
    """Poll /history/<id> until the prompt has outputs."""
    deadline = time.time() + timeout
    last_error = ""
    while time.time() < deadline:
        try:
            data = _get_json(url.rstrip("/") + "/history/" + prompt_id, 30)
        except (urllib.error.URLError, OSError, ValueError) as e:
            last_error = str(e)
            time.sleep(poll)
            continue
        entry = data.get(prompt_id) if isinstance(data, dict) else None
        if isinstance(entry, dict):
            status = entry.get("status") or {}
            if entry.get("outputs"):
                return entry
            if isinstance(status, dict) and status.get("status_str") == "error":
                raise ComfyError("ComfyUI reported an error for %s" % prompt_id)
        time.sleep(poll)
    raise ComfyError("timed out after %ds waiting for %s%s" % (
        timeout, prompt_id, (": " + last_error) if last_error else ""))


def download_images(url: str, entry: Dict[str, object], out_dir: str,
                    row_index: int, timeout: float = 60) -> List[str]:
    """Save every output image as <row>-<n>.png. Returns the paths."""
    os.makedirs(out_dir, exist_ok=True)
    saved: List[str] = []
    outputs = entry.get("outputs") or {}
    if not isinstance(outputs, dict):
        return saved
    n = 0
    for node_out in outputs.values():
        if not isinstance(node_out, dict):
            continue
        images = node_out.get("images") or []
        if not isinstance(images, list):
            continue
        for img in images:
            if not isinstance(img, dict) or not img.get("filename"):
                continue
            if img.get("type", "output") != "output":
                continue
            query = urllib.parse.urlencode({
                "filename": img["filename"],
                "subfolder": img.get("subfolder", ""),
                "type": img.get("type", "output"),
            })
            try:
                with urllib.request.urlopen(
                        url.rstrip("/") + "/view?" + query, timeout=timeout) as r:
                    data = r.read()
            except (urllib.error.URLError, OSError) as e:
                raise ComfyError("cannot download %s: %s" % (img["filename"], e))
            n += 1
            path = os.path.join(out_dir, "%d-%d.png" % (row_index, n))
            with open(path, "wb") as f:
                f.write(data)
            saved.append(path)
    return saved


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------

def state_key(index: int, prompt: str) -> str:
    digest = hashlib.sha1(prompt.encode("utf-8")).hexdigest()[:8]
    return "%d:%s" % (index, digest)


def load_state(path: str) -> Dict[str, object]:
    if not os.path.exists(path):
        return {"done": {}}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {"done": {}}
    if not isinstance(data, dict) or not isinstance(data.get("done"), dict):
        return {"done": {}}
    return data


def save_state(path: str, state: Dict[str, object]) -> None:
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="comfybatch",
        description="Batch image generation through a local ComfyUI server.",
    )
    p.add_argument("prompts", nargs="?", default=None,
                   help="CSV with a prompt column (default: prompts.csv)")
    p.add_argument("--workflow", default=None,
                   help="ComfyUI API workflow JSON (default: workflow_api.json)")
    p.add_argument("--url", default=DEFAULT_URL,
                   help="ComfyUI base URL (default: http://127.0.0.1:8188)")
    p.add_argument("--out", default=DEFAULT_OUT,
                   help="folder for images (default: images)")
    p.add_argument("--state", default=DEFAULT_STATE,
                   help="resume state file (default: state.json)")
    p.add_argument("--positive-node", default=None,
                   help="node id for the positive prompt")
    p.add_argument("--negative-node", default=None,
                   help="node id for the negative prompt")
    p.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT,
                   help="seconds to wait per image (default: 300)")
    p.add_argument("--poll", type=float, default=DEFAULT_POLL,
                   help="seconds between history checks (default: 1)")
    p.add_argument("--dry-run", action="store_true",
                   help="print the patched workflow, send nothing")
    p.add_argument("--json", action="store_true", help="print a JSON summary")
    return p


def _run(args: argparse.Namespace) -> int:
    prompts_path = args.prompts
    workflow_path = args.workflow

    if prompts_path is None and workflow_path is None:
        if os.path.exists("prompts.csv") and os.path.exists("workflow_api.json"):
            prompts_path, workflow_path = "prompts.csv", "workflow_api.json"
        else:
            print("comfybatch: batch images through a local ComfyUI.")
            print("")
            print("1. In ComfyUI, turn on dev mode and use Save (API Format).")
            print("2. Write prompts.csv with a prompt column.")
            print("3. Run:")
            print("   comfybatch prompts.csv --workflow workflow_api.json")
            return 0

    if not prompts_path:
        raise UsageError("give a prompts CSV")
    if not workflow_path:
        raise UsageError("give --workflow workflow_api.json")
    if args.timeout < 1:
        raise UsageError("--timeout must be 1 or more")
    if args.poll < 0.01:
        raise UsageError("--poll must be 0.01 or more")

    rows = load_rows(prompts_path)
    workflow = load_workflow(workflow_path)
    state = load_state(args.state)
    done = state.setdefault("done", {})
    if not isinstance(done, dict):
        done = {}
        state["done"] = done

    client_id = uuid.uuid4().hex
    results: List[Dict[str, object]] = []

    for index, row in enumerate(rows):
        key = state_key(index, str(row["prompt"]))
        patched = patch_workflow(workflow, row, args.positive_node,
                                 args.negative_node)
        if args.dry_run:
            print("# row %d: %s" % (index, str(row["prompt"])[:70]))
            print("#   seed %d, steps %d, %dx%d" % (
                row["seed"], row["steps"], row["width"], row["height"]))
            print(json.dumps(patched, indent=2, sort_keys=True))
            results.append({"row": index, "status": "dry", "files": []})
            continue

        old = done.get(key)
        if isinstance(old, list) and old and all(os.path.exists(p) for p in old):
            results.append({"row": index, "status": "skipped", "files": old})
            print("%-3d skipped (already done)" % index)
            continue

        try:
            prompt_id = queue_prompt(args.url, patched, client_id)
            entry = wait_history(args.url, prompt_id, args.timeout, args.poll)
            files = download_images(args.url, entry, args.out, index)
        except ComfyError as e:
            print("error: %s" % e, file=sys.stderr)
            results.append({"row": index, "status": "failed", "files": [],
                            "error": str(e)})
            continue

        if not files:
            print("error: row %d finished with no images" % index, file=sys.stderr)
            results.append({"row": index, "status": "failed", "files": []})
            continue

        done[key] = files
        save_state(args.state, state)
        results.append({"row": index, "status": "done", "files": files})
        print("%-3d done  %s" % (index, ", ".join(os.path.basename(f) for f in files)))

    ok = all(r["status"] in ("done", "skipped", "dry") for r in results)
    if args.json:
        print(json.dumps({"rows": results, "ok": ok}, indent=2))
    else:
        counts: Dict[str, int] = {}
        for r in results:
            counts[str(r["status"])] = counts.get(str(r["status"]), 0) + 1
        print("")
        print("%d rows: %s" % (len(results), ", ".join(
            "%d %s" % (v, k) for k, v in sorted(counts.items()))))
    return 0 if ok else 1


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return _run(args)
    except UsageError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nstopped", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
