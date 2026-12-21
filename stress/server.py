"""Local web app: isometric PCF viewer with support editing and re-analysis.

    python -m stress.server --pcf stress/samples/L-bend.pcf --port 8765

Serves stress/web/index.html and two JSON endpoints. Everything is standard
library; the browser draws the pipe itself, so nothing is fetched from the
internet.
"""

import argparse
import json
import math
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .analysis import analyse
from .model import LineConditions

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")
DEFAULT_PCF = "stress/samples/L-bend.pcf"

DEFAULT_CONDITIONS = {
    "material": "A106-B", "schedule": "40", "pressure_mpa": 10.0,
    "pressure_op_mpa": 9.0, "t1_c": 20.0, "t2_c": 180.0,
    "t_design_c": 200.0, "basis": "design", "fluid_density": 1000.0,
    "insulation_mm": 0.0, "corrosion_mm": 0.0,
}

STATE = {"pcf": DEFAULT_PCF, "conditions": dict(DEFAULT_CONDITIONS),
         "text": None}   # an uploaded line lives here instead of on disk


def read_pcf(path):
    if not path or not path.lower().endswith(".pcf"):
        raise ValueError("only .pcf files can be opened")
    if not os.path.isfile(path):
        raise ValueError(f"no such PCF: {path}")
    with open(path, encoding="utf-8-sig", errors="replace") as fp:
        return fp.read()


def pcf_text(pcf):
    """Text of the open line: an upload comes from memory, else from disk."""
    if STATE["text"] is not None and pcf == STATE["pcf"]:
        return STATE["text"]
    return read_pcf(pcf)


def conditions_dict(raw):
    cond = dict(DEFAULT_CONDITIONS)
    for key, value in (raw or {}).items():
        if key in LineConditions.__dataclass_fields__:
            cond[key] = value
    return cond


def _components(model):
    """One row per PCF component: the fabrication BOM, not the FE mesh."""
    from . import pipe_tables as pt
    pcf = model.pcf
    if pcf is None:
        return []
    scale = 25.4 if pcf.units_coords.upper().startswith("INCH") else 1.0
    out = []
    for comp in pcf.components:
        ends = comp.ends
        bore = None
        if ends and len(ends[0]) > 3:
            bore = ends[0][3]
        if bore is None:
            bores = [p[3] for _k, p in comp.points if p[3] is not None]
            bore = bores[0] if bores else None
        nps = pt.nps_from_bore(bore, pcf.units_bore) if bore else None
        length = 0.0
        if comp.type == "PIPE" and len(ends) >= 2:
            length = math.dist(ends[0][:3], ends[1][:3]) * scale
        out.append({"type": comp.type, "nps": nps,
                    "length": round(length, 1), "line": comp.pipeline,
                    "skey": comp.skey})
    return out


def model_view(model, conditions, pcf_path):
    nodes = [{"name": n.name,
              "pos": [round(c, 1) for c in n.pos]} for n in model.nodes]
    elements = []
    for k, el in enumerate(model.elements, 1):
        elements.append({
            "id": k, "i": el.i, "j": el.j,
            "from": model.nodes[el.i].name, "to": model.nodes[el.j].name,
            "type": el.comp, "kind": el.kind, "line": el.line,
            "od": round(el.sec.od, 1), "wall": round(el.sec.wall, 2),
            "sif": round(el.sif, 2), "rigid": el.rigid,
            "p1": [round(c, 1) for c in model.nodes[el.i].pos],
            "p2": [round(c, 1) for c in model.nodes[el.j].pos],
        })
    supports = []
    for n in model.nodes:
        if not n.restraints:
            continue
        for kind, label in n.restraints:
            item = {"at": [round(c, 1) for c in n.pos],
                    "node": n.name, "type": kind, "label": label}
            if kind == "SPRING" and n.spring:
                item["k"] = n.spring["k"]
                item["cold"] = n.spring["cold"]
            supports.append(item)
    return {"pcf": pcf_path, "conditions": conditions, "nodes": nodes,
            "elements": elements, "supports": supports,
            "components": _components(model),
            "warnings": list(model.warnings)}


def compact_report(report):
    elements = []
    for el in report["elements"]:
        ends = el["ends"]
        worst = max(ends, key=lambda e: max(e["SL_ratio"], e["SE_ratio"]))
        elements.append({
            "from": el["from"], "to": el["to"], "type": el["type"],
            "line": el["line"], "od": el["od_mm"], "wall": el["wall_mm"],
            "sif": el["sif"], "length": el["length_mm"],
            "SL": worst["SL"], "SL_ratio": worst["SL_ratio"],
            "SE": worst["SE"], "SE_ratio": worst["SE_ratio"],
            "Sh": worst["Sh"], "SA": worst["SA"],
        })
    return {
        "elements": elements,
        "stress_results": report["stress_results"],
        "support_schedule": report["support_schedule"],
        "equilibrium": report["equilibrium"],
        "thermal_movements": report["thermal_movements"],
        "warnings": report["warnings"],
        "recommendations": report["recommendations"],
        "material_table": report["material_table"],
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str))

    def do_GET(self):
        url = urlparse(self.path)
        if url.path in ("/", "/index.html"):
            path = os.path.join(WEB, "index.html")
            with open(path, "rb") as fp:
                self._send(200, fp.read(), "text/html; charset=utf-8")
            return
        if url.path == "/api/model":
            query = parse_qs(url.query)
            pcf = (query.get("pcf") or [STATE["pcf"]])[0]
            try:
                model = _build(pcf_text(pcf), pcf)
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
                return
            self._json(200, model_view(model, STATE["conditions"], pcf))
            return
        self._json(404, {"error": "not found"})

    def _open(self, payload):
        """Open a PCF the browser picked: the text stays in memory."""
        name = str(payload.get("name") or "").strip().replace("\\", "/")
        text = payload.get("text")
        if not name.lower().endswith(".pcf"):
            self._json(400, {"error": "only .pcf files can be opened"})
            return
        if not isinstance(text, str) or not text.strip():
            self._json(400, {"error": "empty PCF"})
            return
        if len(text) > 20_000_000:
            self._json(400, {"error": "PCF is too large"})
            return
        name = os.path.basename(name) or "uploaded.pcf"
        try:
            model = _build(text, name)
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return
        STATE["pcf"] = name
        STATE["text"] = text
        self._json(200, model_view(model, STATE["conditions"], name))

    def do_POST(self):
        url = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._json(400, {"error": "bad JSON body"})
            return
        if url.path == "/api/open":
            self._open(payload)
            return
        if url.path != "/api/analyse":
            self._json(404, {"error": "not found"})
            return
        pcf = payload.get("pcf") or STATE["pcf"]
        conditions = conditions_dict(payload.get("conditions"))
        supports = payload.get("supports")
        try:
            text = pcf_text(pcf)
            model, report = analyse(text, {"default": conditions},
                                    supports=supports)
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return
        STATE["pcf"] = pcf
        STATE["conditions"] = conditions
        view = model_view(model, conditions, pcf)
        self._json(200, {"model": view, "report": compact_report(report)})


def _build(text, pcf):
    from .model import build
    return build(text, {"default": STATE["conditions"]})


def main(argv=None):
    ap = argparse.ArgumentParser(description="PCF isometric viewer")
    ap.add_argument("--pcf", default=DEFAULT_PCF)
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args(argv)
    if not os.path.isfile(args.pcf):
        print(f"warning: {args.pcf} not found, viewer will start empty",
              file=sys.stderr)
    STATE["pcf"] = args.pcf
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"serving http://127.0.0.1:{args.port}  (pcf: {args.pcf})",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
