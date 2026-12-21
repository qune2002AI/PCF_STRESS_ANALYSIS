"""Desktop program: PCF isometric drawing, support editing, B31.3 results.

    python -m stress.desktop --pcf line.pcf
    python -m stress.desktop --smoke          # build the window, analyse, exit

No browser and no HTML: one Tkinter window with a fixed isometric view (no
rotation, as requested), stress-coloured pipe, a displacement overlay and
draggable supports whose type can be changed. Spool numbers are not drawn.
"""

import argparse
import copy
import json
import math
import os
import re
import sys
import tempfile
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, ttk

from stress import analysis as ana
from stress import model as mdl
from stress import pipe_tables as pt
from stress import report as repmod
from stress import valves as vlv
from stress import hangers as hng

YAW, PITCH = -0.62, 0.52          # fixed isometric direction
BG = "#0c111c"
GRID = "#161d2b"
PIPE_IDLE = "#c2cbd8"
MUTED = "#7f8b9d"
ACCENT = "#4c8dff"
DISP_C = "#ffd60a"           # displacement: shape, arrows, value boxes (yellow)
DELTA_C = "#ffb347"          # ΔL (leg growth) labels: amber, apart from the above
PASS_C = "#2ecc71"           # PASS verdict text; also the movement arrows
DIM_EXT = 2.0                # dimension extension lines: x2 the old length
INSULATION = {"없음": 0.0, "글라스울": 64.0, "세라크울": 128.0,
              "미네랄울": 130.0}      # kg/m3, typical pipe-section densities
PALE = "#c9d4dd"            # displacement view: pipe drawn desaturated

# CAESAR II code-stress bands (percent of allowable)
STRESS_BANDS = ((25.0, "#00ffff"), (40.0, "#00ff00"), (60.0, "#ffff00"),
                (75.0, "#ff6600"), (100.0, "#ff00ff"))
STRESS_LEGEND = (("> 100 %", "#ff0000"), ("75 – 100 %", "#ff00ff"),
                 ("60 – 75 %", "#ff6600"), ("40 – 60 %", "#ffff00"),
                 ("25 – 40 %", "#00ff00"), ("< 25 %", "#00ffff"))

# Support names follow spoolyard's catalogue (stress/model.SUPPORT_TYPES).
TYPES = [code for code, _label, _kind in mdl.SUPPORT_TYPES]
TYPE_LABEL = mdl.SUPPORT_LABEL
QUICK = ("ANCHOR", "SHOE", "GUIDE", "AXSTOP", "HANGER", "SPRING-SUPPORT")
QUICK_TEXT = {"ANCHOR": "앵커", "SHOE": "슈", "GUIDE": "가이드",
              "AXSTOP": "축스톱", "HANGER": "행거", "SPRING-SUPPORT": "스프링"}
SCHEDULES = ("10", "20", "40", "80", "STD")
ROUND_UNITS = ("5", "10", "50", "100")     # spacing trailing digits, mm
KIND_COLOR = {"ANCHOR": "#ff5c6c", "Z": "#4c8dff", "LATERAL": "#37c98b",
              "X": "#37c98b", "Y": "#37c98b", "AXIAL": "#f5a524",
              "AXIAL1": "#f5a524", "SPRING": "#b579ff",
              "CONSTANT": "#d08bff", "SNUBBER": "#ff8fd1", "SWAY": "#ffd166",
              "X+Y+Z": "#ff7a45"}
DIR_TEXT = {"ANCHOR": "XYZ", "Z": "Z", "LATERAL": "X/Y", "X": "X",
            "Y": "Y", "AXIAL": "AX", "AXIAL1": "AX1", "SPRING": "Z",
            "CONSTANT": "Z", "SNUBBER": "HS", "SWAY": "SB"}


def kind_color(kind):
    """Colour of a restraint kind; a composite kind takes its first part."""
    if kind in KIND_COLOR:
        return KIND_COLOR[kind]
    return KIND_COLOR.get(mdl.kind_parts(kind)[0] if kind else "", MUTED)


def dir_text(kind):
    return "+".join(dict.fromkeys(DIR_TEXT.get(k, k)
                                  for k in mdl.kind_parts(kind)))
MATERIALS = ["A106-B", "A53-A", "A53-B", "A333-6", "API-5L-B", "API-5L-X42",
             "API-5L-X52", "A335-P11", "A335-P22", "A312-TP304",
             "A312-TP316", "A312-TP316L"]
FLUID = 1000.0

# 유체별 기본 설계·운전 조건 (MPa, °C, kg/m3). 콤보에서 고르면 아래 입력칸을
# 채우고, 현장 조건에 맞게 그대로 수정해서 쓸 수 있다. PCF에 설계·운전 T/P가
# 적혀 있으면 그 값을 먼저 쓰고, 없으면 스팀 기본값을 쓴다.
FLUID_PRESETS = {
    "스팀": {"pressure_mpa": 1.0, "pressure_op_mpa": 0.9,
             "t_design_c": 200.0, "t2_c": 180.0, "density": 5.0},
    "응축수": {"pressure_mpa": 1.0, "pressure_op_mpa": 0.8,
               "t_design_c": 150.0, "t2_c": 130.0, "density": 950.0},
    "열매유": {"pressure_mpa": 0.6, "pressure_op_mpa": 0.5,
               "t_design_c": 300.0, "t2_c": 280.0, "density": 850.0},
}
FLUID_ORDER = ("스팀", "응축수", "열매유")
PCF_FLUID = "PCF 값"
OFF_BG = "#222c40"          # toggle button, not selected
ON_BG = "#2f6fe0"           # toggle button, selected
AXIS_C = {"X": "#ff5c6c", "Y": "#37c98b", "Z": "#4c8dff"}
EXPJT_C = "#ffd166"
MEMBER_C = "#d9b56a"        # structural member (possible support position)
MEMBER_LABEL_C = "#ffe2a3"
LOOP_C = "#8fd694"           # expansion loops (panel, marker, glyph)
LOOP_MIN_PX = 30.0          # the loop glyph never gets smaller than this
LOOP_TAG = "LOOP:"          # node tag that ties a loop record to geometry
# Steam and thermal-oil lines take a symmetric U (ㄷ) expansion loop of four
# 90° long-radius elbows, laid flat (in the plane of the rack): a loop turned
# up or down makes a pocket that holds condensate (steam) or gas / drains
# badly (thermal oil). Older "Z" / "S" records are rebuilt as U.
LOOP_TYPES = (("U", "U루프 4엘보"), ("U6", "UP+U 6엘보"))
LOOP_ELBOWS = {"U": 4, "U6": 6}
LOOP_FLAT_FLUIDS = ("스팀", "응축수", "열매유")
LOOP_BEND_R = 1.5             # loop elbows: long radius, R = 1.5 × OD
LOOP_CORNER = "LOOP-CORNER"   # node tag: the corner (centre point) of a bend
VALVE_C = "#c9a0ff"           # valves (panel, symbol)
VALVE_TAG = "VALVE"           # node tag of nodes a placed valve made
EJ_ANCHOR = "EJ-A"           # main anchors put in for a bellows
SUP_X_C = "#ff3b3b"
SUP_SEL_C = "#ffe600"         # the support picked in the list / drawing           # red X on each support's exact point
LOOP_SHOE = "LOOP-S"          # label of the shoes put under a flat loop
LOOP_DIR_TEXT = {"up": "위", "down": "아래", "left": "좌", "right": "우"}
DIM_OFF_C = "#e0a458"        # dimension that cannot be stretched
X_MARK_C = "#ff4d4d"         # red X on every support attach point
CROWDED_PX = 60              # support points closer than this (px) on screen
                             # draw as small markers, not full 3D symbols
EXTEND_DIRS = ("기존 방향", "+X", "-X", "+Y", "-Y", "+Z", "-Z")


def bundle_dir():
    return getattr(sys, "_MEIPASS",
                   os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def default_pcf():
    # 첫 화면은 실제 프로젝트 아이소(HOS-80A)를 보여 준다.
    for rel in (os.path.join("samples", "demo-line.pcf"),
                os.path.join("samples", "HOS-80A.pcf"),
                os.path.join("samples", "L-bend.pcf"),
                os.path.join("stress", "samples", "HOS-80A.pcf"),
                os.path.join("stress", "samples", "L-bend.pcf")):
        path = os.path.join(bundle_dir(), rel)
        if os.path.isfile(path):
            return path
    return ""


def read_pcf(path):
    with open(path, encoding="utf-8-sig", errors="replace") as fp:
        return fp.read()


# PCF record attributes that carry line design data.
PCF_COND_KEYS = {
    "DESIGN-PRESSURE": "pressure_mpa",
    "DESIGN-PRESS": "pressure_mpa",
    "DESIGN-PR": "pressure_mpa",
    "OPERATING-PRESSURE": "pressure_op_mpa",
    "OPER-PRESSURE": "pressure_op_mpa",
    "OPER-PRESS": "pressure_op_mpa",
    "DESIGN-TEMPERATURE": "t_design_c",
    "DESIGN-TEMP": "t_design_c",
    "OPERATING-TEMPERATURE": "t2_c",
    "OPERATING-TEMP": "t2_c",
    "OPER-TEMP": "t2_c",
}


def _pcf_number(text, pressure):
    """First number in an attribute value, converted from PSI/BAR/kPa/°F."""
    match = re.match(r"\s*(-?\d+(?:[.,]\d+)?)", str(text))
    if not match:
        return None
    value = float(match.group(1).replace(",", "."))
    unit = str(text).upper()
    if pressure:
        if "PSI" in unit:
            value *= 0.00689476
        elif "KPA" in unit:
            value /= 1000.0
        elif "BAR" in unit:
            value *= 0.1
    elif "DEG F" in unit or "DEGF" in unit or "°F" in unit:
        value = (value - 32.0) * 5.0 / 9.0
    return round(value, 3)


def pcf_conditions(text):
    """Design/operating temperature and pressure written on PCF records."""
    found = {}
    for raw in (text or "").splitlines():
        if not raw[:1].isspace():
            continue
        key, _, value = raw.strip().partition(" ")
        key = key.upper().replace("_", "-")
        target = PCF_COND_KEYS.get(key)
        if target is None or target in found:
            continue
        number = _pcf_number(value, "pressure" in target)
        if number is not None and number > 0:
            found[target] = number
    return found


class App:
    def __init__(self, root, path=None):
        self.root = root
        self.text = ""
        self.name = ""
        self.model = None
        self.report = None
        self.supports = []
        self.sel = None
        self.add_mode = False
        self.member_mode = False
        self.loop_mode = False      # click the pipe line to drop a loop there
        self.ej_mode = False        # click the pipe line to drop a bellows
        self.valve_mode = False     # click the pipe line to drop a valve
        self.valve_sel = None       # selected valve: its end node pair
        self.members = []           # [[x, y, z]] steel positions, not supports
        self.loops = []             # loop records (see insert_loop)
        self.loop_uid = 0           # running id that tags loop nodes
        self.drag = None
        self.base = None            # geometry before the support override
        self.base_size = None       # (NPS selector, schedule) the sections use
        self.undo_supports = None   # support list before the last auto run
        self.base_od = []           # outside diameter as the PCF gave it
        self.edit_node = None       # selected node index for geometry edits
        self.view_mode = tk.StringVar(value="stress")
        self.show_dims = tk.BooleanVar(value=True)
        self.solid = tk.BooleanVar(value=True)
        self.show_vectors = tk.BooleanVar(value=True)
        self.show_axial = tk.BooleanVar(value=True)
        self.show_disp_vals = tk.BooleanVar(value=True)  # yellow value boxes
        # where an elbow's movement / ΔL is read: "corner" = the elbow's axis
        # intersection (tangent lines meet), "weld" = its two weld ends
        self.disp_point = tk.StringVar(value="corner")
        self.show_axes = tk.BooleanVar(value=True)
        self.pan = None             # (x, y) where a pan drag started
        self.geo_undo = []          # geometry snapshots for 형상 되돌리기
        self.loop_win = None
        self.disp_vec = {}
        self.fluid_density = FLUID_PRESETS["스팀"]["density"]
        self.dim_spans = {}         # canvas text item -> editable pipe length
        self.dim_box = self.dim_entry = None
        self.dim_sel_span = None    # clicked dimension, ready to type over
        self.loop_sel = None        # selected loop record
        self.ej_sel = None          # selected expansion joint (node pair)
        self.dim_size = tk.IntVar(value=9)
        self.label_size = tk.IntVar(value=5)
        self.delta_size = tk.IntVar(value=10)  # ΔL labels
        self.disp_size = tk.IntVar(value=7)    # displacement value boxes
        self.loop_sym = tk.IntVar(value=100)   # loop symbol size, percent
        self.dim_font = tkfont.Font(family="Segoe UI", size=9)
        self.label_font = tkfont.Font(family="Segoe UI", size=5)
        self.size_font = tkfont.Font(family="Segoe UI", size=9,
                                     weight="bold")
        self.label_bold = tkfont.Font(family="Segoe UI", size=5, weight="bold")
        self.disp_font = tkfont.Font(family="Segoe UI", size=7, weight="bold")
        self.disp_small = tkfont.Font(family="Segoe UI", size=7)
        self.delta_font = tkfont.Font(family="Segoe UI", size=10)
        self.disp_factor = 1.0
        self.center = [0.0, 0.0, 0.0]
        self.scale = 0.05
        self.ox = self.oy = 0.0
        self.zoom = 1.0

        root.title("PCF 배관응력 · ISO")
        root.configure(bg=BG)
        root.geometry("1280x800")
        self._build_ui()
        if path and os.path.isfile(path):
            self.load(read_pcf(path), path)

    # ------------------------------------------------------------------ ui
    @staticmethod
    def toggle(parent, text, var, value=None, command=None, **extra):
        """Push-button style radio/check: blue when selected, grey when not."""
        opts = dict(text=text, variable=var, indicatoron=False, bg=OFF_BG,
                    fg="#e8eef7", selectcolor=ON_BG, activebackground="#2c3a55",
                    activeforeground="white", relief="flat", offrelief="flat",
                    bd=0, padx=8, pady=2, cursor="hand2")
        if command:
            opts["command"] = command
        opts.update(extra)
        if value is None:
            return tk.Checkbutton(parent, **opts)
        return tk.Radiobutton(parent, value=value, **opts)

    def _build_ui(self):
        bar = tk.Frame(self.root, bg="#131a27", padx=8, pady=6)
        bar.pack(side="top", fill="x")
        tk.Button(bar, text="PCF 열기", command=self.open_dialog,
                  bg="#222c40", fg="#e8eef7", relief="flat",
                  activebackground="#2c3a55", padx=10).pack(side="left")
        tk.Button(bar, text="저장", command=self.save_pcf,
                  bg="#222c40", fg="#e8eef7", relief="flat",
                  activebackground="#2c3a55", padx=10).pack(side="left",
                                                             padx=(6, 0))
        tk.Button(bar, text="리포트", command=self.save_report,
                  bg="#1b2434", fg="#9fc0ff", relief="flat",
                  activebackground="#2c3a55", padx=10).pack(side="left",
                                                             padx=(6, 0))
        tk.Button(bar, text="해석 실행", command=self.run,
                  bg="#1f8f5a", fg="white", activebackground="#27a86b",
                  relief="flat", padx=14).pack(
                      side="left", padx=(6, 0))
        tk.Button(bar, text="루프 계산기", command=self.open_loop_calc,
                  bg="#1b2434", fg="#8fd694", relief="flat",
                  activebackground="#2c3a55", padx=10).pack(side="left",
                                                             padx=(6, 0))
        self.file_label = tk.Label(bar, text="PCF 없음", bg="#131a27",
                                   fg=MUTED)
        self.file_label.pack(side="left", padx=12)
        self.status = tk.Label(bar, text="", bg="#131a27", fg=MUTED)
        self.status.pack(side="right")

        # second row: view toggles. Selected = blue, not selected = grey.
        bar = tk.Frame(self.root, bg="#131a27", padx=8, pady=4)
        bar.pack(side="top", fill="x")
        tk.Label(bar, text="보기", bg="#131a27", fg=MUTED).pack(side="left")
        for label, value in (("응력 %", "stress"), ("변위", "disp"),
                             ("둘 다", "both")):
            self.toggle(bar, label, self.view_mode, value,
                        self.on_view_change).pack(side="left", padx=(4, 0))
        tk.Frame(bar, bg="#2a3550", width=1, height=18).pack(side="left",
                                                             padx=8)
        for label, var in (("치수", self.show_dims), ("3D 관", self.solid),
                           ("방향 화살표", self.show_vectors),
                           ("변위값", self.show_disp_vals),
                           ("ΔL", self.show_axial),
                           ("XYZ 축", self.show_axes)):
            self.toggle(bar, label, var, None, self.on_view_change).pack(
                side="left", padx=(4, 0))
        tk.Label(bar, text="엘보 변위점", bg="#131a27", fg=MUTED).pack(
            side="left", padx=(8, 2))
        for label, value in (("엘보축", "corner"), ("용접점", "weld")):
            self.toggle(bar, label, self.disp_point, value,
                        self.on_view_change).pack(side="left", padx=(2, 0))
        tk.Label(bar, text="3D 투명도 %", bg="#131a27", fg=MUTED).pack(
            side="left", padx=(8, 2))
        self.v_alpha = tk.IntVar(value=90)
        alpha_box = tk.Spinbox(bar, from_=0, to=100, increment=10, width=4,
                               textvariable=self.v_alpha, command=self.redraw,
                               bg="#131a27", fg="#e8eef7",
                               buttonbackground="#222c40",
                               insertbackground="#e8eef7", relief="flat")
        alpha_box.pack(side="left")
        alpha_box.bind("<Return>", lambda e: self.redraw())
        alpha_box.bind("<FocusOut>", lambda e: self.redraw())
        for label, var in (("치수글자", self.dim_size),
                           ("라벨글자", self.label_size),
                           ("ΔL글자", self.delta_size),
                           ("변위글자", self.disp_size)):
            tk.Label(bar, text=label, bg="#131a27", fg=MUTED).pack(
                side="left", padx=(8, 2))
            tk.Spinbox(bar, from_=5, to=20, width=3, textvariable=var,
                       command=self.on_font_change, bg="#131a27",
                       fg="#e8eef7", buttonbackground="#222c40",
                       insertbackground="#e8eef7", relief="flat").pack(
                           side="left")
        for text, step in (("−", -1), ("+", 1)):
            tk.Button(bar, text=text, command=lambda s=step: self.zoom_step(s),
                      width=2, bg="#222c40", fg="#e8eef7", relief="flat",
                      activebackground="#2c3a55").pack(side="left", padx=(6, 0))
        self.zoom_label = tk.Label(bar, text="100 %", bg="#131a27", fg=MUTED,
                                   width=6)
        self.zoom_label.pack(side="left")
        tk.Button(bar, text="FIT", command=self.reset_view,
                  bg="#20406b", fg="#cfe4ff", relief="flat", padx=10,
                  activebackground="#2c3a55",
                  activeforeground="white").pack(side="left", padx=(6, 0))
        tk.Button(bar, text="보기 초기화", command=self.reset_view,
                  bg="#222c40", fg="#e8eef7", relief="flat",
                  padx=10).pack(side="left", padx=(6, 0))
        tk.Label(bar, text="가운데·Shift+드래그=이동 / F=FIT", bg="#131a27",
                 fg=MUTED, font=("Segoe UI", 8)).pack(side="left", padx=8)

        body = tk.Frame(self.root, bg=BG)
        body.pack(side="top", fill="both", expand=True)

        # properties split into two columns, both resizable and foldable
        self.panel_w = {"left": 300, "right": 300}
        self.panel_open = {"left": True, "right": True}
        self.left_holder, self.left_panel = self._scrolling_panel(body, 300)
        self.left_holder.pack(side="left", fill="y")
        self.left_grip, self.left_arrow = self._panel_grip(body, "left")
        self.left_grip.pack(side="left", fill="y")

        self.cv = tk.Canvas(body, bg=BG, highlightthickness=0)
        self.cv.pack(side="left", fill="both", expand=True)
        self.cv.bind("<Configure>", self.on_canvas_configure)
        self.cv.bind("<Button-1>", self.on_press)
        self.cv.bind("<B1-Motion>", self.on_drag)
        self.cv.bind("<ButtonRelease-1>", self.on_release)
        self.cv.bind("<MouseWheel>", self.on_wheel)
        self.cv.bind("<Button-4>", lambda e: self.zoom_at(1.15, e.x, e.y))
        self.cv.bind("<Button-5>", lambda e: self.zoom_at(1 / 1.15, e.x, e.y))
        for key in ("<plus>", "<equal>", "<KP_Add>"):
            self.root.bind(key, lambda e: self.zoom_step(1))
        for key in ("<minus>", "<KP_Subtract>"):
            self.root.bind(key, lambda e: self.zoom_step(-1))
        self.root.bind("<Home>", lambda e: self.reset_view())
        self.root.bind("<Control-s>", lambda e: self.save_pcf())
        # by key code too: with the Korean IME on, Ctrl+Z arrives as ㅋ
        self.root.bind("<Control-Key>",
                       lambda e: self.on_undo_key(e)
                       if e.keycode == 90 or e.keysym in ("z", "Z")
                       else None)
        self.root.bind("<Escape>", self.cancel_modes)
        self.cv.bind("<Button-3>", self.on_right_click)
        self.cv.bind("<Double-Button-1>", self.on_dim_double)
        self.root.bind("<Key>", self.on_key)
        self.cv.bind("<Button-2>", self.pan_start)
        self.cv.bind("<B2-Motion>", self.pan_move)
        self.cv.bind("<ButtonRelease-2>", self.pan_end)

        self.right_holder, self.right_panel = self._scrolling_panel(body, 300)
        self.right_holder.pack(side="right", fill="y")
        self.right_grip, self.right_arrow = self._panel_grip(body, "right")
        self.right_grip.pack(side="right", fill="y")
        self._build_panel(self.left_panel, self.right_panel)

    def _panel_grip(self, parent, side):
        """Splitter: drag to resize that panel, click the arrow to fold it."""
        grip = tk.Frame(parent, bg="#1d2740", width=8,
                        cursor="sb_h_double_arrow")
        grip.pack_propagate(False)
        arrow = tk.Label(grip, text="◀" if side == "left" else "▶",
                         bg="#1d2740", fg="#8fa3c0", cursor="hand2",
                         font=("Segoe UI", 7))
        arrow.pack(expand=True)
        state = {"x": None, "moved": False}

        def press(event):
            state["x"] = event.x_root
            state["moved"] = False

        def move(event):
            if state["x"] is None:
                return
            delta = event.x_root - state["x"]
            state["x"] = event.x_root
            if abs(delta) >= 1:
                state["moved"] = True
            self._drag_panel(side, delta)

        def release(_event):
            if state["x"] is not None and not state["moved"]:
                self.toggle_panel(side)
            state["x"] = None

        for widget in (grip, arrow):
            widget.bind("<Button-1>", press)
            widget.bind("<B1-Motion>", move)
            widget.bind("<ButtonRelease-1>", release)
        return grip, arrow

    def _drag_panel(self, side, delta):
        width = self.panel_w[side] + (delta if side == "left" else -delta)
        self.panel_w[side] = int(max(160, min(560, width)))
        self.panel_open[side] = True
        self._apply_panel(side)

    def _apply_panel(self, side):
        holder = self.left_holder if side == "left" else self.right_holder
        arrow = self.left_arrow if side == "left" else self.right_arrow
        open_ = self.panel_open[side]
        # Tk treats width=0 as "natural size", so a folded column is 1 px
        holder.configure(width=self.panel_w[side] if open_ else 1)
        if side == "left":
            arrow.configure(text="◀" if open_ else "▶")
        else:
            arrow.configure(text="▶" if open_ else "◀")

    def toggle_panel(self, side):
        """Fold a property column away, or bring it back at its last width."""
        self.panel_open[side] = not self.panel_open[side]
        self._apply_panel(side)

    def _scrolling_panel(self, parent, width):
        """A fixed-width property column that scrolls on its own."""
        holder = tk.Frame(parent, bg="#0f1522", width=width)
        holder.pack_propagate(False)
        sb = tk.Scrollbar(holder, orient="vertical")
        sb.pack(side="right", fill="y")
        pc = tk.Canvas(holder, bg="#0f1522", highlightthickness=0,
                       yscrollcommand=sb.set)
        pc.pack(side="left", fill="both", expand=True)
        sb.configure(command=pc.yview)
        inner = tk.Frame(pc, bg="#0f1522")
        win = pc.create_window(0, 0, window=inner, anchor="nw")
        inner.bind("<Configure>",
                   lambda e: pc.configure(scrollregion=pc.bbox("all")))
        pc.bind("<Configure>", lambda e: pc.itemconfigure(win, width=e.width))

        def wheel(event):
            if pc.winfo_height() < inner.winfo_height():
                pc.yview_scroll(int(-event.delta / 120), "units")
        holder.bind("<Enter>",
                    lambda e: self.root.bind_all("<MouseWheel>", wheel))
        holder.bind("<Leave>", lambda e: self.root.unbind_all("<MouseWheel>"))
        return holder, inner

    def _build_panel(self, left, right):
        def section(title, col="right", colour=None):
            """A titled box whose title folds it open/closed (▼/▶)."""
            parent = left if col == "left" else right
            box = tk.Frame(parent, bg="#0f1522",
                           highlightbackground=colour or "#1d2740",
                           highlightcolor=colour or "#1d2740",
                           highlightthickness=1)
            box.pack(side="top", fill="x", padx=8, pady=(8, 0))
            head = tk.Label(box, text="▼ " + title, bg="#131a27",
                            fg=colour or MUTED, anchor="w", padx=6, pady=2,
                            cursor="hand2", font=("Segoe UI", 9, "bold"))
            head.pack(side="top", fill="x")
            frame = tk.Frame(box, bg="#0f1522", padx=8, pady=6)
            frame.pack(side="top", fill="x")

            def fold(_event=None):
                if frame.winfo_ismapped():
                    frame.pack_forget()
                    head.configure(text="▶ " + title)
                else:
                    frame.pack(side="top", fill="x")
                    head.configure(text="▼ " + title)
                self.section_open[title] = frame.winfo_ismapped() or \
                    head.cget("text").startswith("▼")

            head.bind("<Button-1>", fold)
            self.section_fold[title] = fold
            return frame

        self.section_open, self.section_fold = {}, {}

        cond = section("설계 조건", "left")
        self.v_material = tk.StringVar(value="A106-B")
        self.v_schedule = tk.StringVar(value="40")
        self.v_pressure = tk.StringVar(value="1")
        self.v_pressure_op = tk.StringVar(value="0.9")
        self.v_t2 = tk.StringVar(value="180")
        self.v_t_design = tk.StringVar(value="200")
        # MDMT: blank = expansion range from installation (20 °C); below it
        # the full range MDMT -> hot is checked (B31.3 319.3.1)
        self.v_tmin = tk.StringVar(value="")
        self.v_ins_mm = tk.StringVar(value="100")
        self.v_ins_density = tk.StringVar(value=f"{INSULATION['미네랄울']:g}")
        self.v_wind = tk.StringVar(value="0")
        self.v_seismic = tk.StringVar(value="0")
        self.v_wind_z = tk.StringVar(value="")
        self.v_seismic_z = tk.StringVar(value="")
        self.v_f = tk.StringVar(value="1.0")
        self.v_fluid = tk.StringVar(value="스팀")
        self.fluid_box = ttk.Combobox(
            cond, textvariable=self.v_fluid, width=14, state="readonly",
            values=[PCF_FLUID] + list(FLUID_ORDER))
        self.v_nps = tk.StringVar(value="PCF")
        self.sched_box = ttk.Combobox(cond, textvariable=self.v_schedule,
                                      values=list(SCHEDULES), width=14,
                                      state="readonly")
        self.nps_box = ttk.Combobox(
            cond, textvariable=self.v_nps, width=14, state="readonly",
            values=["PCF"] + [f"{n:g}" for n in sorted(pt.OD_MM)])
        def field(var, parent=None):
            return tk.Entry(parent or cond, textvariable=var, width=16,
                            bg="#131a27", fg="#e8eef7",
                            insertbackground="#e8eef7", relief="flat")

        rows = (("유체", self.fluid_box),
                ("재질", ttk.Combobox(cond, textvariable=self.v_material,
                                     values=MATERIALS, width=14,
                                     state="readonly")),
                ("스케줄", self.sched_box),
                ("배관경 (NPS)", self.nps_box),
                ("설계압력 (MPa)", tk.Entry(cond, textvariable=self.v_pressure,
                                       width=16, bg="#131a27", fg="#e8eef7",
                                       insertbackground="#e8eef7",
                                       relief="flat")),
                ("운전압력 (MPa)", tk.Entry(cond,
                                       textvariable=self.v_pressure_op,
                                       width=16, bg="#131a27", fg="#e8eef7",
                                       insertbackground="#e8eef7",
                                       relief="flat")),
                ("설계온도 (°C)", tk.Entry(cond,
                                      textvariable=self.v_t_design, width=16,
                                      bg="#131a27", fg="#e8eef7",
                                      insertbackground="#e8eef7",
                                      relief="flat")),
                ("운전온도 (°C)", tk.Entry(cond, textvariable=self.v_t2, width=16,
                                      bg="#131a27", fg="#e8eef7",
                                      insertbackground="#e8eef7",
                                      relief="flat")),
                ("최저온도 MDMT (°C)", field(self.v_tmin)),
                )
        for i, (label, widget) in enumerate(rows):
            tk.Label(cond, text=label, bg="#0f1522", fg=MUTED,
                     anchor="w").grid(row=i, column=0, sticky="w", pady=2)
            widget.grid(row=i, column=1, sticky="ew", pady=2)
        cond.grid_columnconfigure(1, weight=1)

        # insulation: material picks the density, thickness defaults to 100
        extra = tk.Frame(cond, bg="#0f1522")
        extra.grid(row=len(rows), column=0, columnspan=2, sticky="ew",
                   pady=(2, 0))
        self.v_ins_mat = tk.StringVar(value="미네랄울")

        def line(r):
            f = tk.Frame(extra, bg="#0f1522")
            f.grid(row=r, column=0, sticky="w", pady=1)
            return f

        def small(parent, var, width=6):
            box = field(var, parent)
            box.configure(width=width, disabledbackground="#0b101a",
                          disabledforeground="#4f5a6b")
            return box

        row0 = line(0)
        tk.Label(row0, text="보온재", bg="#0f1522", fg=MUTED).pack(side="left")
        ins_box = ttk.Combobox(row0, textvariable=self.v_ins_mat, width=8,
                               state="readonly",
                               values=list(INSULATION) + ["직접입력"])
        ins_box.pack(side="left", padx=(4, 0))
        ins_box.bind("<<ComboboxSelected>>", self.on_insulation_change)
        row1 = line(1)
        for label, var in (("보온 mm", self.v_ins_mm),
                           ("밀도 kg/m³", self.v_ins_density)):
            tk.Label(row1, text=label, bg="#0f1522", fg=MUTED).pack(
                side="left")
            small(row1, var, 5).pack(side="left", padx=(3, 6))
        self.v_ins_density.trace_add("write", lambda *_: self.sync_ins_mat())

        # occasional loads and f: a box is editable (and applied) only while
        # its check is on; off means not used (wind/seismic 0, f = 1.0)
        self.use_wind = tk.BooleanVar(value=False)
        self.use_seismic = tk.BooleanVar(value=False)
        self.use_f = tk.BooleanVar(value=False)
        self.check_fields = {}
        tk.Label(extra, text="☑ = 적용·수정 (Z 빈칸 = X와 같음)",
                 bg="#0f1522", fg=MUTED, font=("Segoe UI", 7)).grid(
                     row=2, column=0, sticky="w")
        for r, (flag, items) in enumerate((
                (self.use_wind, (("풍 X N/m²", self.v_wind),
                                 ("Z", self.v_wind_z))),
                (self.use_seismic, (("지진 X g", self.v_seismic),
                                    ("Z", self.v_seismic_z))),
                (self.use_f, (("f 허용계수", self.v_f),))), start=3):
            row = line(r)
            tk.Checkbutton(row, variable=flag, bg="#0f1522",
                           activebackground="#0f1522", selectcolor="#131a27",
                           fg="#e8eef7", padx=0,
                           command=self.sync_check_fields).pack(side="left")
            boxes = []
            for label, var in items:
                tk.Label(row, text=label, bg="#0f1522", fg=MUTED).pack(
                    side="left")
                box = small(row, var, 6 if label != "Z" else 5)
                box.pack(side="left", padx=(3, 5))
                boxes.append(box)
            self.check_fields[str(flag)] = (flag, boxes)
        self.sync_check_fields()
        rows_after_extra = len(rows) + 1
        self.sched_box.bind("<<ComboboxSelected>>",
                            self.sync_schedule_options)
        self.nps_box.bind("<<ComboboxSelected>>",
                          self.sync_schedule_options)
        self.fluid_box.bind("<<ComboboxSelected>>", self.on_fluid_change)

        self.v_basis = tk.StringVar(value="design")
        basis_row = tk.Frame(cond, bg="#0f1522")
        basis_row.grid(row=rows_after_extra, column=0, columnspan=2,
                       sticky="w", pady=(4, 0))
        tk.Label(basis_row, text="해석 기준", bg="#0f1522",
                 fg=MUTED).pack(side="left")
        for text, value in (("설계", "design"), ("운전", "oper")):
            self.toggle(basis_row, text, self.v_basis, value).pack(
                side="left", padx=(4, 0))

        # SL basis for the sustained check and eq.(1b): A = installed supports
        # (CAESAR L14, default); B = also the operating state with lifted
        # shoes removed, the larger governing (B31.3 302.3.5(c), conservative)
        self.v_sl_state = tk.StringVar(value="installed")
        sl_row = tk.Frame(cond, bg="#0f1522")
        sl_row.grid(row=rows_after_extra + 1, column=0, columnspan=2,
                    sticky="w", pady=(4, 0))
        tk.Label(sl_row, text="SL 기준", bg="#0f1522",
                 fg=MUTED).pack(side="left")
        for text, value in (("A 설치", "installed"), ("B 들림포함", "both")):
            self.toggle(sl_row, text, self.v_sl_state, value).pack(
                side="left", padx=(4, 0))

        # spring rate / cold load of the selected spring (or sway brace)
        spr = tk.Frame(cond, bg="#0f1522")
        spr.grid(row=rows_after_extra + 2, column=0, columnspan=2,
                 sticky="ew", pady=(4, 0))
        self.v_k = tk.StringVar(value="30")
        self.v_cold = tk.StringVar(value="0")
        for c, (label, var) in enumerate((("k N/mm", self.v_k),
                                          ("cold N", self.v_cold))):
            tk.Label(spr, text=label, bg="#0f1522", fg=MUTED).grid(
                row=0, column=c * 2, sticky="w")
            tk.Entry(spr, textvariable=var, width=8, bg="#131a27",
                     fg="#e8eef7", insertbackground="#e8eef7",
                     relief="flat").grid(row=0, column=c * 2 + 1, sticky="ew",
                                         padx=(4, 8))
        for var in (self.v_k, self.v_cold):
            var.trace_add("write", lambda *_: self.on_spring_edit())

        sup = section("서포트", "left")
        self.listbox = tk.Listbox(sup, height=7, bg="#131a27", fg="#e8eef7",
                                  selectbackground="#24324c", bd=0,
                                  highlightthickness=0, activestyle="none")
        self.listbox.pack(side="top", fill="x")
        self.listbox.bind("<<ListboxSelect>>", self.on_select_support)
        row = tk.Frame(sup, bg="#0f1522")
        row.pack(side="top", fill="x", pady=(6, 0))
        self.add_btn = tk.Button(row, text="+ 추가", width=7,
                                 command=self.toggle_add, bg=OFF_BG,
                                 fg="#e8eef7", relief="flat")
        self.add_btn.pack(side="left")
        tk.Button(row, text="삭제", width=7, command=self.delete_support,
                  bg="#3a2230", fg="#ff9aa3", relief="flat").pack(
                      side="left", padx=6)

        # structural member positions: not supports, only where one could go
        mrow = tk.Frame(sup, bg="#0f1522")
        mrow.pack(side="top", fill="x", pady=(4, 0))
        self.member_btn = tk.Button(mrow, text="+ 부재위치", width=10,
                                    command=self.toggle_member, bg=OFF_BG,
                                    fg=MEMBER_C, relief="flat")
        self.member_btn.pack(side="left")
        tk.Button(mrow, text="부재 지우기", command=self.clear_members,
                  bg="#1b2434", fg=MUTED, relief="flat").pack(
                      side="left", padx=6)
        self.member_label = tk.Label(mrow, text="0개", bg="#0f1522",
                                     fg=MUTED)
        self.member_label.pack(side="left")

        self.show_sup_text = tk.BooleanVar(value=True)
        self.toggle(sup, "도면에 이름·방향 표기", self.show_sup_text, None,
                    self.redraw).pack(side="top", fill="x", pady=(6, 0))

        # quick type buttons: 3 x 2 grid so none is cut off at panel width
        quick = tk.Frame(sup, bg="#0f1522")
        quick.pack(side="top", fill="x", pady=(4, 0))
        self.quick_btns = {}
        for i, code in enumerate(QUICK):
            btn = tk.Button(quick, text=QUICK_TEXT[code], relief="flat",
                            bg="#1b2434",
                            fg=kind_color(mdl.SUPPORT_KIND[code]),
                            activebackground="#28344a",
                            command=lambda c=code: self.set_type(c))
            btn.grid(row=i // 3, column=i % 3, sticky="ew",
                     padx=(0 if i % 3 == 0 else 3, 0), pady=(0, 3))
            self.quick_btns[code] = btn
        for col in range(3):
            quick.grid_columnconfigure(col, weight=1, uniform="q")

        # type selector first, then its reference drawing underneath
        trow = tk.Frame(sup, bg="#0f1522")
        trow.pack(side="top", fill="x", pady=(6, 0))
        tk.Label(trow, text="타입", bg="#0f1522", fg=MUTED).pack(side="left")
        self.v_type = tk.StringVar(value=TYPE_LABEL["SHOE"])
        self.type_box = ttk.Combobox(trow, textvariable=self.v_type,
                                     values=[TYPE_LABEL[t] for t in TYPES],
                                     state="readonly")
        self.type_box.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self.type_box.bind("<<ComboboxSelected>>", self.on_type_change)

        # reference drawing of the chosen type: front + side, name underneath
        tk.Label(sup, text="형상 및 도면 심볼 (참고용)", bg="#0f1522", fg=MUTED,
                 anchor="w").pack(side="top", fill="x", pady=(3, 0))
        self.ref_cv = tk.Canvas(sup, height=210, bg="#0b101a",
                                highlightthickness=1,
                                highlightbackground="#1d2740")
        self.ref_cv.pack(side="top", fill="x")
        self.ref_cv.bind("<Configure>", lambda e: self.draw_reference())

        auto = section("자동 서포트 추천 (자동 추가생성)", "right")
        self.opt_mode = tk.StringVar(value="keep")
        for text, value in (("기존서포트 고정 및 최적 서포트 추천", "keep"),
                            ("기존서포트 변경 및 최적 서포트 추천", "change"),
                            ("기존서포트 무시 및 최적 서포트 추천", "ignore")):
            self.toggle(auto, text, self.opt_mode, value,
                        anchor="w").pack(side="top", fill="x", pady=(0, 2))
        tk.Label(auto, text="서포트 간격 기준", bg="#0f1522", fg=MUTED,
                 anchor="w").pack(side="top", fill="x", pady=(4, 0))
        self.opt_spacing = tk.StringVar(value="code")
        sprow = tk.Frame(auto, bg="#0f1522")
        sprow.pack(side="top", fill="x")
        for i, (text, value) in enumerate(
                (("해석 최적", "opt"), ("규정 스팬", "code"),
                 ("구조물 간격", "grid"), ("부재위치만", "member"))):
            self.toggle(sprow, text, self.opt_spacing, value,
                        self.on_spacing_change).grid(
                            row=i // 2, column=i % 2, sticky="ew",
                            padx=(0 if i % 2 == 0 else 3, 0), pady=(0, 3))
        for col in range(2):
            sprow.grid_columnconfigure(col, weight=1, uniform="s")
        grow = tk.Frame(auto, bg="#0f1522")
        grow.pack(side="top", fill="x", pady=(3, 0))
        tk.Label(grow, text="구조물 간격 m", bg="#0f1522",
                 fg=MUTED).pack(side="left")
        self.v_grid = tk.StringVar(value="3")
        self.grid_box = ttk.Combobox(grow, textvariable=self.v_grid, width=5,
                                     values=["2", "3", "4", "5", "6"])
        self.grid_box.pack(side="left", padx=4)
        rrow = tk.Frame(auto, bg="#0f1522")
        rrow.pack(side="top", fill="x", pady=(3, 0))
        tk.Label(rrow, text="간격 단위 mm", bg="#0f1522",
                 fg=MUTED).pack(side="left")
        self.v_round = tk.StringVar(value="100")
        ttk.Combobox(rrow, textvariable=self.v_round,
                     values=list(ROUND_UNITS), width=5,
                     state="readonly").pack(side="left", padx=4)
        self.span_hint = tk.Label(auto, text="", bg="#0f1522", fg=MUTED,
                                  anchor="w", justify="left",
                                  wraplength=270, font=("Segoe UI", 8))
        self.span_hint.pack(side="top", fill="x")
        self.on_spacing_change()
        optrow = tk.Frame(auto, bg="#0f1522")
        optrow.pack(side="top", fill="x", pady=(4, 0))
        tk.Label(optrow, text="허용 변위 mm", bg="#0f1522",
                 fg=MUTED).pack(side="left")
        self.v_disp_limit = tk.StringVar(value="25")
        tk.Entry(optrow, textvariable=self.v_disp_limit, width=5,
                 bg="#131a27", fg="#e8eef7", insertbackground="#e8eef7",
                 relief="flat").pack(side="left", padx=4)
        btns = tk.Frame(auto, bg="#0f1522")
        btns.pack(side="top", fill="x", pady=(4, 0))
        tk.Button(btns, text="자동 배치", relief="flat", bg="#1f3d2b",
                  fg="#8fd694", command=self.run_optimizer).pack(
                      side="left", fill="x", expand=True)
        tk.Button(btns, text="되돌리기", relief="flat", bg="#222c40",
                  fg="#e8eef7", command=self.undo_optimizer).pack(
                      side="left", padx=(4, 0))

        # the old 형상 편집 panel is gone from view: leg length = drag/edit
        # a dimension, undo = Ctrl+Z, even spacing and end extension = the
        # pipe's right-click menu. Its widgets stay (unshown) as the state
        # those functions read.
        edit = tk.Frame(right, bg="#0f1522")
        self.v_sup_space = tk.StringVar(value="3000")
        self.v_mem_space = tk.StringVar(value="6000")
        self.edit_label = tk.Label(edit, text="절점을 클릭해 선택",
                                   bg="#0f1522", fg=MUTED, anchor="w")
        self.edit_label.pack(side="top", fill="x")
        leg = tk.Frame(edit, bg="#0f1522")
        leg.pack(side="top", fill="x", pady=(4, 0))
        tk.Label(leg, text="레그", bg="#0f1522", fg=MUTED).grid(row=0, column=0)
        self.v_leg = tk.StringVar()
        self.leg_box = ttk.Combobox(leg, textvariable=self.v_leg, width=9,
                                    state="readonly", values=[])
        self.leg_box.grid(row=0, column=1, padx=4)
        self.leg_box.bind("<<ComboboxSelected>>", self.on_leg_change)
        self.v_len = tk.StringVar(value="")
        tk.Label(leg, text="길이", bg="#0f1522", fg=MUTED).grid(row=1, column=0)
        tk.Entry(leg, textvariable=self.v_len, width=10, bg="#131a27",
                 fg="#e8eef7", insertbackground="#e8eef7",
                 relief="flat").grid(row=1, column=1, padx=4, pady=2)
        tk.Button(leg, text="적용", width=5, relief="flat", bg="#222c40",
                  fg="#e8eef7", command=self.apply_leg_length).grid(
                      row=1, column=2)
        # loop size entries live in the loop panel further down; the leg
        # fallback (계산기 → 적용) still needs them here as plain vars
        self.v_loop_w = tk.StringVar(value="1000")
        self.v_loop_h = tk.StringVar(value="1500")
        self.v_loop_pos = tk.StringVar(value="50")
        self.v_loop_dir = tk.StringVar(value="right")   # flat: steam / oil
        self.v_loop_type = tk.StringVar(value="U")
        self.v_loop_lift = tk.StringVar(value="1000")   # U6: rise to upper tier
        self.v_loop_auto = tk.BooleanVar(value=True)
        self.v_ej_len = tk.StringVar(value="300")
        # EJMA: 1st guide within 4D of the bellows, 2nd within 14D of the 1st
        self.v_ej_guides = tk.BooleanVar(value=True)

        # editable support / member spacing along the selected leg
        space = tk.Frame(edit, bg="#0f1522")
        space.pack(side="top", fill="x", pady=(6, 0))
        for row_i, (label, key, target, text) in enumerate(
                (("서포트 간격", "v_sup_space", "supports", "배치"),
                 ("부재 간격", "v_mem_space", "members", "생성"))):
            tk.Label(space, text=label + " mm", bg="#0f1522", fg=MUTED).grid(
                row=row_i, column=0, sticky="w")
            tk.Entry(space, textvariable=getattr(self, key), width=8,
                     bg="#131a27", fg="#e8eef7", insertbackground="#e8eef7",
                     relief="flat").grid(row=row_i, column=1, padx=4, pady=2)
            tk.Button(space, text=text, width=5, relief="flat", bg="#222c40",
                      fg="#e8eef7",
                      command=lambda t=target: self.distribute_along_leg(t)
                      ).grid(row=row_i, column=2)



        ext = tk.Frame(edit, bg="#0f1522")
        ext.pack(side="top", fill="x", pady=(6, 0))
        tk.Label(ext, text="끝점 연장", bg="#0f1522", fg=MUTED).pack(
            side="left")
        self.v_ext_dir = tk.StringVar(value=EXTEND_DIRS[0])
        ttk.Combobox(ext, textvariable=self.v_ext_dir, values=EXTEND_DIRS,
                     width=8, state="readonly").pack(side="left", padx=4)
        self.v_ext_len = tk.StringVar(value="1000")
        tk.Entry(ext, textvariable=self.v_ext_len, width=6, bg="#131a27",
                 fg="#e8eef7", insertbackground="#e8eef7",
                 relief="flat").pack(side="left")
        tk.Button(ext, text="연장", relief="flat", bg="#222c40",
                  fg="#e8eef7", command=self.extend_end).pack(
                      side="left", padx=(4, 0))
        tk.Button(edit, text="형상 되돌리기", relief="flat", bg="#222c40",
                  fg="#e8eef7", command=self.undo_geometry).pack(
                      side="top", fill="x", pady=(6, 0))

        # --------------------------------------------------- loop panel
        lpanel = section("루프 — 배관선 클릭으로 배치", "right", LOOP_C)
        tk.Label(lpanel, text="타입", bg="#0f1522", fg=MUTED).pack(
            side="top", fill="x")
        ltype = tk.Frame(lpanel, bg="#0f1522")
        ltype.pack(side="top", fill="x")
        for code, text in LOOP_TYPES:
            self.toggle(ltype, text, self.v_loop_type, code,
                        command=self.on_loop_type).pack(side="left",
                                                        padx=(0, 3))
        srow = tk.Frame(lpanel, bg="#0f1522")
        srow.pack(side="top", fill="x", pady=(4, 0))
        for label, var in (("폭 W", self.v_loop_w), ("높이 H", self.v_loop_h),
                           ("상승", self.v_loop_lift)):
            tk.Label(srow, text=label, bg="#0f1522", fg=MUTED).pack(side="left")
            box = tk.Entry(srow, textvariable=var, width=5, bg="#131a27",
                           fg="#e8eef7", insertbackground="#e8eef7",
                           relief="flat")
            box.pack(side="left", padx=(3, 6))
            # Enter on a size re-applies it to the selected loop at once
            box.bind("<Return>", lambda e: self.live_loop_update(sized=True))
        sym = tk.Frame(lpanel, bg="#0f1522")
        sym.pack(side="top", fill="x", pady=(3, 0))
        tk.Label(sym, text="심볼 크기 %", bg="#0f1522", fg=MUTED).pack(
            side="left")
        sym_box = tk.Spinbox(sym, from_=30, to=300, increment=10, width=5,
                             textvariable=self.loop_sym,
                             command=self.redraw, bg="#131a27",
                             fg="#e8eef7", buttonbackground="#222c40",
                             insertbackground="#e8eef7", relief="flat")
        sym_box.pack(side="left", padx=(4, 0))
        sym_box.bind("<Return>", lambda e: self.redraw())
        sym_box.bind("<FocusOut>", lambda e: self.redraw())
        self.toggle(lpanel, "적정길이 자동산정 (ΔT·허용응력)",
                    self.v_loop_auto, None).pack(side="top", fill="x",
                                                 pady=(4, 0))
        drow = tk.Frame(lpanel, bg="#0f1522")
        drow.pack(side="top", fill="x", pady=(3, 0))
        tk.Label(drow, text="루프 방향", bg="#0f1522", fg=MUTED).pack(
            side="left")
        for text, value in (("위", "up"), ("아래", "down"),
                            ("좌", "left"), ("우", "right")):
            self.toggle(drow, text, self.v_loop_dir, value,
                        command=self.live_loop_update).pack(side="left",
                                                            padx=(3, 0))
        brow = tk.Frame(lpanel, bg="#0f1522")
        brow.pack(side="top", fill="x", pady=(4, 0))
        self.loop_btn = tk.Button(brow, text="+ 루프위치 찍기", width=12,
                                  relief="flat", bg=OFF_BG, fg=LOOP_C,
                                  command=self.toggle_loop)
        self.loop_btn.pack(side="left")
        self.loop_label = tk.Label(brow, text="0개", bg="#0f1522", fg=MUTED)
        self.loop_label.pack(side="left", padx=(6, 0))
        self.loop_list = tk.Listbox(lpanel, height=4, bg="#131a27",
                                    fg=LOOP_C, selectbackground="#24324c",
                                    bd=0, highlightthickness=0,
                                    activestyle="none",
                                    font=("Consolas", 8))
        self.loop_list.pack(side="top", fill="x", pady=(4, 0))
        self.loop_list.bind("<<ListboxSelect>>", self.on_select_loop)
        lbrow = tk.Frame(lpanel, bg="#0f1522")
        lbrow.pack(side="top", fill="x", pady=(3, 0))
        tk.Button(lbrow, text="선택 삭제", relief="flat", bg="#3a2230",
                  fg="#ff9aa3", command=self.delete_selected_loop).pack(
                      side="left")
        tk.Button(lbrow, text="전체 삭제", relief="flat", bg="#1b2434",
                  fg=MUTED, command=self.clear_loops).pack(side="left",
                                                           padx=(4, 0))
        tk.Button(lbrow, text="적용", relief="flat", bg="#1f3d2b",
                  fg="#8fd694", command=self.apply_loop_changes).pack(
                      side="right")
        lcrow = tk.Frame(lpanel, bg="#0f1522")
        lcrow.pack(side="top", fill="x", pady=(3, 0))
        tk.Button(lcrow, text="EJ와 비교", relief="flat", bg="#3a3520",
                  fg=EXPJT_C, command=self.compare_loop_ej).pack(side="left")
        tk.Button(lcrow, text="EJ로 변환", relief="flat", bg="#3a3520",
                  fg=EXPJT_C,
                  command=lambda: self.convert_selected("loop")).pack(
                      side="left", padx=(4, 0))
        self.loop_hint = tk.Label(
            lpanel, text="스팀·열매유는 U루프(ㄷ)를 좌/우 수평으로 둡니다 — "
                         "위/아래로 세우면 응축수·에어 포켓이 생깁니다. "
                         "UP+U(6엘보)는 '상승'만큼 올라가 상부 단에서 좌/우 "
                         "U를 만들고 내려옵니다. 루프를 선택한 채 타입·방향을 "
                         "누르면 바로 바뀌고, 치수는 입력 후 Enter. Ctrl+Z 되돌리기. "
                         "적정길이: 루프가 놓인 직관 런(앵커·엘보까지)의 "
                         "열팽창을 각 레그가 받는 가이드 캔틸레버 "
                         "H=√(3EDΔ/S_A), W=H/2. 런 중앙에 둘수록 작아집니다. "
                         "선택 후 [적용]으로 치수 변경, Delete로 삭제.",
            bg="#0f1522", fg=MUTED, anchor="w", wraplength=270,
            justify="left", font=("Segoe UI", 8))
        self.loop_hint.pack(side="top", fill="x")

        # ------------------------------------- expansion joint panel
        epanel = section("익스펜션 조인트 — 배관선 클릭으로 배치", "right",
                         EXPJT_C)
        erow = tk.Frame(epanel, bg="#0f1522")
        erow.pack(side="top", fill="x")
        tk.Label(erow, text="길이 mm", bg="#0f1522", fg=MUTED).pack(side="left")
        tk.Entry(erow, textvariable=self.v_ej_len, width=6, bg="#131a27",
                 fg="#e8eef7", insertbackground="#e8eef7",
                 relief="flat").pack(side="left", padx=(3, 8))
        self.ej_btn = tk.Button(erow, text="+ 익스펜션 추가", width=13,
                                relief="flat", bg=OFF_BG, fg=EXPJT_C,
                                command=self.toggle_ej)
        self.ej_btn.pack(side="left")
        self.ej_label = tk.Label(erow, text="0개", bg="#0f1522", fg=MUTED)
        self.ej_label.pack(side="left", padx=(6, 0))
        tk.Checkbutton(epanel, text="양옆 가이드 슈 자동 (EJMA 4D / +14D)",
                       variable=self.v_ej_guides, bg="#0f1522", fg=MUTED,
                       selectcolor="#131a27", activebackground="#0f1522",
                       activeforeground="#e8eef7", anchor="w",
                       font=("Segoe UI", 8)).pack(side="top", fill="x",
                                                   pady=(3, 0))
        self.ej_list = tk.Listbox(epanel, height=4, bg="#131a27",
                                  fg=EXPJT_C, selectbackground="#24324c",
                                  bd=0, highlightthickness=0,
                                  activestyle="none", font=("Consolas", 8))
        self.ej_list.pack(side="top", fill="x", pady=(4, 0))
        self.ej_list.bind("<<ListboxSelect>>", self.on_select_ej)
        ebrow = tk.Frame(epanel, bg="#0f1522")
        ebrow.pack(side="top", fill="x", pady=(3, 0))
        tk.Button(ebrow, text="선택 삭제", relief="flat", bg="#3a2230",
                  fg="#ff9aa3", command=self.delete_expansion).pack(
                      side="left")
        tk.Button(ebrow, text="전체 삭제", relief="flat", bg="#1b2434",
                  fg=MUTED, command=self.clear_expansions).pack(
                      side="left", padx=(4, 0))
        ecrow = tk.Frame(epanel, bg="#0f1522")
        ecrow.pack(side="top", fill="x", pady=(3, 0))
        tk.Button(ecrow, text="루프와 비교", relief="flat", bg="#1f3d2b",
                  fg=LOOP_C,
                  command=lambda: self.compare_selected("ej")).pack(
                      side="left")
        tk.Button(ecrow, text="루프로 변환", relief="flat", bg="#1f3d2b",
                  fg=LOOP_C,
                  command=lambda: self.convert_selected("ej")).pack(
                      side="left", padx=(4, 0))
        tk.Label(epanel, text="벨로우즈는 축방향 유연 요소(expjt)로 모델에 "
                              "들어가 해석·EJ 이동량에 반영됩니다. 앵커·가이드로 "
                              "압력추력을 받도록 배치하세요.",
                 bg="#0f1522", fg=MUTED, anchor="w", wraplength=270,
                 justify="left", font=("Segoe UI", 8)).pack(
                     side="top", fill="x", pady=(3, 0))

        # ------------------------------------------------------ valve panel
        vpanel = section("밸브 — 배관선 클릭으로 배치", "right", VALVE_C)
        vrow = tk.Frame(vpanel, bg="#0f1522")
        vrow.pack(side="top", fill="x")
        self.v_valve_type = tk.StringVar(value=vlv.TYPES["GATE"][0])
        ttk.Combobox(vrow, textvariable=self.v_valve_type, width=14,
                     state="readonly",
                     values=[t[0] for t in vlv.TYPES.values()]).pack(
                         side="left")
        self.v_valve_class = tk.StringVar(value="150")
        ttk.Combobox(vrow, textvariable=self.v_valve_class, width=5,
                     state="readonly",
                     values=[str(c) for c in vlv.CLASSES]).pack(
                         side="left", padx=(4, 0))
        tk.Label(vrow, text="#", bg="#0f1522", fg=MUTED).pack(side="left")
        vrow2 = tk.Frame(vpanel, bg="#0f1522")
        vrow2.pack(side="top", fill="x", pady=(3, 0))
        tk.Label(vrow2, text="무게 kg", bg="#0f1522", fg=MUTED).pack(
            side="left")
        self.v_valve_wt = tk.StringVar(value="")
        self.v_valve_wt_entry = tk.Entry(
            vrow2, textvariable=self.v_valve_wt, width=6, bg="#131a27",
            fg="#e8eef7", insertbackground="#e8eef7", relief="flat")
        self.v_valve_wt_entry.pack(side="left", padx=(3, 4))
        self.v_valve_flg = tk.BooleanVar(value=True)
        tk.Checkbutton(vrow2, text="양쪽 WN 플랜지", variable=self.v_valve_flg,
                       bg="#0f1522", fg=MUTED, selectcolor="#131a27",
                       activebackground="#0f1522",
                       font=("Segoe UI", 8)).pack(side="left")
        vrow3 = tk.Frame(vpanel, bg="#0f1522")
        vrow3.pack(side="top", fill="x", pady=(3, 0))
        self.valve_btn = tk.Button(vrow3, text="+ 밸브 추가", width=12,
                                   relief="flat", bg=OFF_BG, fg=VALVE_C,
                                   command=self.toggle_valve)
        self.valve_btn.pack(side="left")
        self.valve_label = tk.Label(vrow3, text="0개", bg="#0f1522", fg=MUTED)
        self.valve_label.pack(side="left", padx=(6, 0))
        self.valve_list = tk.Listbox(vpanel, height=4, bg="#131a27",
                                     fg=VALVE_C, selectbackground="#24324c",
                                     bd=0, highlightthickness=0,
                                     activestyle="none", font=("Consolas", 8))
        self.valve_list.pack(side="top", fill="x", pady=(4, 0))
        self.valve_list.bind("<<ListboxSelect>>", self.on_select_valve)
        vbrow = tk.Frame(vpanel, bg="#0f1522")
        vbrow.pack(side="top", fill="x", pady=(3, 0))
        tk.Button(vbrow, text="선택 삭제", relief="flat", bg="#3a2230",
                  fg="#ff9aa3", command=self.delete_valve).pack(side="left")
        tk.Button(vbrow, text="무게 적용", relief="flat", bg="#2a2440",
                  fg=VALVE_C, command=self.apply_valve_weight).pack(
                      side="left", padx=(4, 0))
        tk.Label(vpanel, text="밸브는 강체(배관의 10배 강성)+자중 집중하중으로 "
                              "들어가 지속응력·서포트 하중·유연성에 반영됩니다. "
                              "무게 빈칸 = 자료값(B16.10 면간, WCB 카탈로그 "
                              "대표값). 기어·액추에이터가 있으면 무게를 입력해 "
                              "[무게 적용]. PCF의 밸브도 목록에 나옵니다.",
                 bg="#0f1522", fg=MUTED, anchor="w", wraplength=270,
                 justify="left", font=("Segoe UI", 8)).pack(
                     side="top", fill="x", pady=(3, 0))

        # ------------------------------------- hangers / nozzle loads panel
        hpanel = section("스프링 행거 선정 · 노즐 하중", "right", "#7fd1ff")
        hrow = tk.Frame(hpanel, bg="#0f1522")
        hrow.pack(side="top", fill="x")
        tk.Button(hrow, text="스프링 행거 자동선정", relief="flat",
                  bg="#1b3346", fg="#7fd1ff",
                  command=self.design_hangers).pack(side="left")
        tk.Button(hrow, text="노즐(앵커) 하중표", relief="flat",
                  bg="#1b3346", fg="#7fd1ff",
                  command=self.show_nozzle_table).pack(side="left",
                                                       padx=(4, 0))
        tk.Label(hpanel, text="스프링 서포트(행거) 위치의 운전하중·열이동을 "
                              "구해 가변 스프링 사이즈·강성·설치하중을 고릅니다 "
                              "(변동률 ≤25%, 넘으면 콘스턴트 권장). 노즐 "
                              "하중표는 앵커별 SUS/OPE/EXP/(MDMT)/OCC 하중과 "
                              "최대값입니다. 설계조건에 MDMT를 넣으면 "
                              "최저~최고 온도 전체 범위로 팽창응력을 검토합니다.",
                 bg="#0f1522", fg=MUTED, anchor="w", wraplength=270,
                 justify="left", font=("Segoe UI", 8)).pack(
                     side="top", fill="x", pady=(3, 0))

        res = section("결과", "right")
        self.result = tk.Text(res, height=9, bg="#0f1522", fg="#e8eef7",
                              bd=0, highlightthickness=0, wrap="word",
                              font=("Consolas", 9))
        self.result.pack(side="top", fill="both", expand=True)
        self.result.configure(state="disabled")
        tk.Label(right, text="지지점을 끌어 이동 · 목록에서 선택해 형식 변경",
                 bg="#0f1522", fg=MUTED, wraplength=272, justify="left",
                 font=("Segoe UI", 8)).pack(side="top", padx=10, pady=8)

    # --------------------------------------------------------------- inputs
    # condition keys the panel has no field for: taken from a conditions file
    # next to the PCF (<name>.conditions.json) when one is there
    FILE_ONLY_KEYS = ("t1_c", "corrosion_mm", "mill_tol_pct", "fluid_density",
                      "liberal_allowable", "cycles", "wall_mm")

    def conditions(self):
        base = self._conditions_ui()
        for key in self.FILE_ONLY_KEYS:
            if key in getattr(self, "file_conditions", {}):
                base[key] = self.file_conditions[key]
        return base

    def on_insulation_change(self, _event=None):
        """A material sets its density; choosing one with no thickness yet
        sets the usual 100 mm, '없음' clears the thickness."""
        name = self.v_ins_mat.get()
        if name not in INSULATION:
            return
        self._ins_sync = True
        self.v_ins_density.set(f"{INSULATION[name]:g}")
        self._ins_sync = False
        if name == "없음":
            self.v_ins_mm.set("0")
        elif num(self.v_ins_mm.get(), 0.0) <= 0:
            self.v_ins_mm.set("100")

    def sync_ins_mat(self):
        """A typed density shows as its material, or as 직접입력."""
        if getattr(self, "_ins_sync", False) or not hasattr(self, "v_ins_mat"):
            return
        d = num(self.v_ins_density.get(), None)
        match = next((n for n, v in INSULATION.items()
                      if d is not None and n != "없음" and abs(v - d) < 0.5),
                     None)
        self.v_ins_mat.set(match or "직접입력")

    def sync_check_fields(self):
        """Fields behind an unticked check are locked (and not applied)."""
        for flag, boxes in getattr(self, "check_fields", {}).values():
            for box in boxes:
                box.configure(state="normal" if flag.get() else "disabled")

    def _conditions_ui(self):
        wind = self.use_wind.get() if hasattr(self, "use_wind") else True
        quake = self.use_seismic.get() if hasattr(self, "use_seismic") else True
        use_f = self.use_f.get() if hasattr(self, "use_f") else True
        return {"material": self.v_material.get(), "schedule": self.v_schedule.get(),
                "pressure_mpa": num(self.v_pressure.get(), 10.0),
                "pressure_op_mpa": num(self.v_pressure_op.get(), 9.0),
                "t1_c": 20.0,
                "t2_c": num(self.v_t2.get(), 180.0),
                "t_design_c": num(self.v_t_design.get(), 200.0),
                "t_min_c": (num(self.v_tmin.get(), None)
                            if hasattr(self, "v_tmin") else None),
                "insulation_mm": num(self.v_ins_mm.get(), 0.0),
                "insulation_density": num(self.v_ins_density.get(), 0.0),
                "wind_n_m2": num(self.v_wind.get(), 0.0) if wind else 0.0,
                "seismic_g": num(self.v_seismic.get(), 0.0) if quake else 0.0,
                "wind_z_n_m2": (num(self.v_wind_z.get(), None) if wind
                                else 0.0),
                "seismic_z_g": (num(self.v_seismic_z.get(), None) if quake
                                else 0.0),
                "f_factor": num(self.v_f.get(), 1.0) if use_f else 1.0,
                "basis": self.v_basis.get() if hasattr(self, "v_basis") else "design",
                "sl_support_state": (self.v_sl_state.get()
                                     if hasattr(self, "v_sl_state")
                                     else "installed"),
                "corrosion_mm": 0.0,
                "fluid_density": getattr(self, "fluid_density", FLUID)}

    def fluid_values(self, name=None):
        """Preset values for the picker; 'PCF 값' merges the PCF's own T/P."""
        name = name or self.v_fluid.get()
        data = dict(FLUID_PRESETS["스팀"])
        if name == PCF_FLUID:
            data.update(pcf_conditions(getattr(self, "text", "") or ""))
        elif name in FLUID_PRESETS:
            data = dict(FLUID_PRESETS[name])
        return data

    def apply_fluid(self, name=None):
        """Fill the editable design/operating fields from the fluid picker."""
        data = self.fluid_values(name)
        self.v_pressure.set(f"{data['pressure_mpa']:g}")
        self.v_pressure_op.set(f"{data['pressure_op_mpa']:g}")
        self.v_t_design.set(f"{data['t_design_c']:g}")
        self.v_t2.set(f"{data['t2_c']:g}")
        self.fluid_density = data.get("density", FLUID)

    def on_fluid_change(self, _event=None):
        note = ""
        if (self.v_fluid.get() == PCF_FLUID and
                not pcf_conditions(getattr(self, "text", "") or "")):
            self.v_fluid.set("스팀")
            note = " (PCF에 T/P 속성이 없어 스팀 기본값)"
        self.apply_fluid()
        self.write_result(
            f"유체 기본값 적용: {self.v_fluid.get()}{note} — 설계 "
            f"{self.v_pressure.get()} MPa / {self.v_t_design.get()} °C, 운전 "
            f"{self.v_pressure_op.get()} MPa / {self.v_t2.get()} °C "
            "(값은 직접 수정 가능)")

    def auto_defaults(self):
        """Default to the largest run's NPS and the schedule that matches it."""
        if not self.base or not self.base.elements:
            return
        biggest = max(self.base.elements, key=lambda e: e.sec.od)
        nps = pt.nps_from_od(biggest.sec.od)
        if nps in pt.OD_MM and hasattr(self, "v_nps"):
            self.v_nps.set(f"{nps:g}")
        sched = pt.nearest_schedule(nps, biggest.sec.wall)
        if hasattr(self, "v_schedule"):
            self.v_schedule.set(sched)
        self.sync_schedule_options()
        # keep the loaded sections: only an explicit NPS change re-sections
        self.base_size = (self.v_nps.get(), sched)

    def selected_nps(self):
        """NPS that limits the schedule list: the pick, or the smallest leg."""
        choice = self.v_nps.get() if hasattr(self, "v_nps") else "PCF"
        if choice and choice != "PCF":
            try:
                return float(choice)
            except ValueError:
                pass
        if self.base and self.base.elements:
            return min(pt.nps_from_od(e.sec.od) for e in self.base.elements)
        return None

    def sync_schedule_options(self, _event=None):
        """Schedule 20 is published for NPS 8 and up: hide and reject it below."""
        if not hasattr(self, "sched_box"):
            return
        nps = self.selected_nps()
        allowed = ([s for s in SCHEDULES if s != "20"]
                   if nps is not None and nps < 8.0 else list(SCHEDULES))
        self.sched_box.configure(values=allowed)
        if self.v_schedule.get().strip().upper() not in allowed:
            self.v_schedule.set("40")
            self.write_result("스케줄 20은 ASME B36.10M에서 NPS 8 이상만 "
                              "게시됩니다 — 스케줄 40으로 되돌렸습니다.")

    def round_unit(self):
        """Trailing-digit step for member / support positions (mm)."""
        try:
            return max(1.0, float(self.v_round.get()))
        except (tk.TclError, ValueError, AttributeError):
            return 100.0

    def snap_on_pipe(self, pos):
        """Closest point on the pipe, rounded along its leg to the unit."""
        if not self.model:
            return [round(c, 1) for c in pos]
        unit = self.round_unit()
        best = None
        for el in self.model.elements:
            a = self.model.nodes[el.i].pos
            b = self.model.nodes[el.j].pos
            length = math.dist(a, b)
            if length < 1e-6:
                continue
            u = [(b[k] - a[k]) / length for k in range(3)]
            t = sum((pos[k] - a[k]) * u[k] for k in range(3))
            t = max(0.0, min(length, t))
            foot = [a[k] + u[k] * t for k in range(3)]
            gap = math.dist(foot, pos)
            if best is None or gap < best[0]:
                best = (gap, a, u, t, length)
        if best is None:
            return [round(c, 1) for c in pos]
        _gap, a, u, t, length = best
        t = min(length, round(t / unit) * unit)
        return [round(a[k] + u[k] * t, 1) for k in range(3)]

    def context_type(self, pos):
        """A shoe/guide on an elbow or riser becomes the proper variant."""
        kind = self.v_type_code()
        if not self.model:
            return kind
        best = None
        for el in self.model.elements:
            a = self.model.nodes[el.i].pos
            b = self.model.nodes[el.j].pos
            length = math.dist(a, b)
            if length < 1e-6:
                continue
            u = [(b[k] - a[k]) / length for k in range(3)]
            t = sum((pos[k] - a[k]) * u[k] for k in range(3))
            t = max(0.0, min(length, t))
            foot = [a[k] + u[k] * t for k in range(3)]
            gap = math.dist(foot, pos)
            if best is None or gap < best[0]:
                best = (gap, el.kind, abs(u[2]) > 0.9)
        if best is None:
            return kind
        _gap, elbow, vertical = best
        if vertical:            # a riser keeps its own clamp / guide family
            if kind in ("SHOE", "BASE-SUPPORT", "U-BOLT"):
                return "RISER-CLAMP"
            if kind in ("GUIDE", "BASE-GUIDE"):
                return "RISER-GUIDE"
        if elbow:
            if kind in ("SHOE", "BASE-SUPPORT"):
                return "TRUNNION-SHOE"
            if kind in ("GUIDE", "BASE-GUIDE"):
                return "TRUNNION-GUIDE"
        return kind

    def cancel_modes(self, _event=None):
        """ESC / right click: leave member or support placement."""
        changed = (self.member_mode or self.add_mode or self.loop_mode or
                   getattr(self, "ej_mode", False) or
                   getattr(self, "valve_mode", False))
        if self.loop_mode:
            self.toggle_loop()
        if self.member_mode:
            self.toggle_member()
        if self.add_mode:
            self.toggle_add()
        if getattr(self, "ej_mode", False):
            self.toggle_ej()
        if getattr(self, "valve_mode", False):
            self.toggle_valve()
        if changed:
            self.write_result("배치 모드 종료 — 일반 마우스 이동 상태입니다.")
        return "break"

    def distribute_along_leg(self, target):
        """Place supports or member marks on the selected leg at a spacing."""
        if self.edit_node is None or not self.base:
            self.write_result("절점을 클릭해 레그를 먼저 선택하세요.")
            return
        nb = self.selected_leg()
        idx = None if nb is None else self.element_between(nb, self.edit_node)
        if idx is None:
            self.write_result("간격 배치: 선택 레그가 한 요소가 아닙니다 "
                              "(인접 절점을 고르세요).")
            return
        step = num((self.v_sup_space if target == "supports"
                    else self.v_mem_space).get(), 0.0)
        self.distribute_between(nb, self.edit_node, target, step)

    def straight_run_nodes(self, el):
        """End nodes of the whole straight run an element lies on (through
        plain in-line nodes), so spacing covers the full leg."""
        nodes = self.base.nodes
        a, b = nodes[el.i].pos, nodes[el.j].pos
        span = math.dist(a, b) or 1.0
        u = [(b[k] - a[k]) / span for k in range(3)]

        def walk(start, prev):
            cur, back = start, prev
            while True:
                nxt = [m for m in self.base_neighbours(cur) if m != back]
                if len(nxt) != 1 or len(self.base_neighbours(cur)) != 2:
                    return cur
                e = self.base.elements[self.element_between(cur, nxt[0])]
                if e.kind != "pipe":
                    return cur
                p, q = nodes[cur].pos, nodes[nxt[0]].pos
                d = math.dist(p, q) or 1.0
                if abs(sum((q[k] - p[k]) / d * u[k] for k in range(3))) < 0.999:
                    return cur
                back, cur = cur, nxt[0]

        return walk(el.i, el.j), walk(el.j, el.i)

    def distribute_between(self, na, nb, target, step):
        """Supports / member marks every `step` mm from node na to nb."""
        a = self.base.nodes[na].pos
        b = self.base.nodes[nb].pos
        length = math.dist(a, b)
        if step < 10 or length < step:
            self.write_result(f"간격 {step:.0f} mm가 레그 {length:.0f} mm에 "
                              "맞지 않습니다.")
            return
        u = [(b[k] - a[k]) / length for k in range(3)]
        self.push_geometry()
        made, t = 0, step
        while t < length - 1.0:
            pos = [a[k] + u[k] * t for k in range(3)]
            if target == "supports":
                item = {"at": [round(c, 1) for c in pos],
                        "type": self.context_type(pos), "label": "ADD"}
                if not self._same_support(item):
                    self.supports.append(item)
                    made += 1
            else:
                self.members.append(self.snap_on_pipe(pos))
                made += 1
            t += step
        self.update_member_count()
        what = "서포트" if target == "supports" else "부재위치"
        self.after_edit(f"{what} {made}개 배치: 간격 {step:.0f} mm")

    def open_end_near(self, x, y, px=14):
        """An open end node (one element) under the cursor, or None."""
        if not self.base:
            return None
        best = None
        for n in self.base.nodes:
            if len(self.base_neighbours(n.id)) != 1:
                continue
            p = self.project(n.pos)
            d = math.hypot(p[0] - x, p[1] - y)
            if d <= px and (best is None or d < best[0]):
                best = (d, n.id)
        return best[1] if best else None

    def pipe_menu(self, event):
        """Right-click on the pipe: even spacing on its straight run, and
        extension at an open end (the old 형상 편집 panel's tools)."""
        if not self.base:
            return
        menu = tk.Menu(self.root, tearoff=0)
        end = self.open_end_near(event.x, event.y)
        point, dist = self.nearest_pipe(event.x, event.y)
        el = None
        if point is not None and dist < 15:
            el = self.element_containing(self.snap_on_pipe(point))
        if el is not None and el.kind == "pipe":
            na, nb = self.straight_run_nodes(el)
            run = math.dist(self.base.nodes[na].pos, self.base.nodes[nb].pos)
            menu.add_command(
                label=f"이 직관({run / 1000:.1f} m)에 서포트 균등 배치…",
                command=lambda: self.ask_spacing(na, nb, "supports"))
            menu.add_command(
                label="이 직관에 부재위치 균등 생성…",
                command=lambda: self.ask_spacing(na, nb, "members"))
        if end is not None:
            if el is not None:
                menu.add_separator()
            sub = tk.Menu(menu, tearoff=0)
            for choice in EXTEND_DIRS:
                sub.add_command(label=choice,
                                command=lambda c=choice: self.ask_extend(end, c))
            menu.add_cascade(
                label=f"끝점 {self.base.nodes[end].name} 연장", menu=sub)
        if menu.index("end") is None:
            return
        menu.add_separator()
        menu.add_command(label="되돌리기 (Ctrl+Z)", command=self.on_undo_key)
        menu.tk_popup(event.x_root, event.y_root)

    def ask_spacing(self, na, nb, target):
        from tkinter import simpledialog
        var = self.v_sup_space if target == "supports" else self.v_mem_space
        what = "서포트" if target == "supports" else "부재위치"
        step = simpledialog.askfloat(
            f"{what} 균등 배치", f"{what} 간격 (mm)",
            initialvalue=num(var.get(), 3000.0), minvalue=10.0,
            parent=self.root)
        if not step:
            return
        var.set(f"{step:g}")
        self.distribute_between(na, nb, target, step)

    def ask_extend(self, nid, choice):
        from tkinter import simpledialog
        length = simpledialog.askfloat(
            "끝점 연장", f"{choice} 연장 길이 (mm)",
            initialvalue=num(self.v_ext_len.get(), 1000.0), minvalue=10.0,
            parent=self.root)
        if not length:
            return
        self.v_ext_len.set(f"{length:g}")
        self.v_ext_dir.set(choice)
        self.edit_node = nid
        self.extend_end()

    def open_dialog(self):
        path = filedialog.askopenfilename(
            title="PCF / 프로젝트 열기",
            filetypes=[("PCF 와 프로젝트", "*.pcf *.json"),
                       ("PCF", "*.pcf"), ("프로젝트 (*.json)", "*.json"),
                       ("모든 파일", "*.*")])
        if not path:
            return
        if path.lower().endswith(".json"):
            self.load_project(path)
        else:
            self.load(read_pcf(path), path)
        self.run()

    def load(self, text, path):
        self.text = text
        self.name = os.path.basename(path)
        self.file_label.configure(text=self.name)
        # PCF의 설계·운전 T/P를 우선 쓰고, 없으면 스팀 기본값을 채운다.
        self.v_fluid.set(PCF_FLUID if pcf_conditions(text) else "스팀")
        self.apply_fluid()
        # <name>.conditions.json beside the PCF (e.g. from caesar_import)
        # sets the line conditions, including what the panel has no field for
        self.file_conditions = {}
        side = os.path.splitext(path)[0] + ".conditions.json"
        if os.path.isfile(side):
            try:
                with open(side, encoding="utf-8-sig") as fp:
                    raw = json.load(fp)
                c = raw.get("lines", raw)
                c = c.get("default") or next(iter(c.values()))
                self.file_conditions = dict(c)
                self.apply_conditions(c)
                if "fluid_density" in c:
                    self.fluid_density = c["fluid_density"]
            except (OSError, ValueError, StopIteration, AttributeError):
                self.file_conditions = {}
        self.base = mdl.build(text, {"default": self.conditions()})
        self.model = self.base
        self.base_size = ("PCF", self.v_schedule.get().strip() or "40")
        self.base_od = [el.sec.od for el in self.base.elements]
        self.members = []
        self.loops = []
        self.loop_uid = 0
        self.loop_sel = None
        self.ej_sel = None
        self.valve_sel = None
        self.update_member_count()
        self.refresh_loop_list()
        self.refresh_ej_list()
        self.refresh_valve_list()
        self.auto_defaults()
        self.sync_supports()
        self.report = None
        self.sel = None
        self.edit_node = None
        self.refresh_legs()
        self.fit_view()
        self.refresh_list()
        self.fit()

    def sync_supports(self):
        """Take the support list from the restraints, keeping the variant."""
        previous = list(getattr(self, "supports", None) or [])
        self.supports = []
        for node in self.model.nodes:
            for kind, label in node.restraints:
                item = {"at": [round(c, 1) for c in node.pos],
                        "type": mdl.support_code(kind), "label": label}
                # a PCF written by this program names the exact type in the
                # label (SKEY), e.g. GUIDE-REST for its LATERAL and Z parts
                code = str(label or "").split("/")[0].upper()
                if (code in mdl.SUPPORT_KIND and
                        kind in mdl.kind_parts(mdl.SUPPORT_KIND[code])):
                    item["type"] = code
                if kind == "SPRING" and node.spring:
                    item["k"] = node.spring["k"]
                    item["cold"] = node.spring["cold"]
                if kind == "SWAY" and node.sway_k:
                    item["k"] = node.sway_k
                if node.gap.get(kind):
                    item["gap"] = node.gap[kind]
                if node.mu:
                    item["mu"] = node.mu
                if kind == "Z" and node.liftoff is not None:
                    item["one_sided"] = bool(node.liftoff)
                if node.disp:
                    item["disp"] = list(node.disp)
                # a restraint only carries the axis: keep the riser / trunnion
                # (or any other) type the user picked for this very spot
                for old in previous:
                    if (kind in mdl.kind_parts(
                            mdl.SUPPORT_KIND.get(old["type"], "")) and
                            math.dist(old["at"], item["at"]) < 2.0):
                        item["type"] = old["type"]
                        for key in ("k", "cold", "gap", "mu", "disp"):
                            if key in old:
                                item[key] = old[key]
                        break
                if not self._same_support(item):
                    self.supports.append(item)

    def _same_support(self, item):
        return any(s["type"] == item["type"] and
                   math.dist(s["at"], item["at"]) < 2.0
                   for s in self.supports)

    # -------------------------------------------------------------- analysis
    def resize_sections(self):
        """Schedule / NPS selector: re-section every leg of the model."""
        choice = self.v_nps.get() if hasattr(self, "v_nps") else "PCF"
        sched = self.v_schedule.get().strip() or "40"
        if sched.upper() in ("20", "SCH20"):
            sizes = [float(choice) if choice != "PCF" else
                     pt.nps_from_od(self.base_od[i])
                     for i in range(len(self.base.elements))]
            if any(nps < 8.0 for nps in sizes):
                self.write_result("스케줄 20은 NPS 8 이상에서만 지원됩니다 "
                                  "(ASME B36.10M). 더 큰 관경을 선택하세요.")
                return False
        if getattr(self, "base_size", None) == (choice, sched):
            return True
        for i, el in enumerate(self.base.elements):
            od = self.base_od[i] if i < len(self.base_od) else el.sec.od
            nps = pt.nps_from_od(od)
            if choice != "PCF":
                nps = float(choice)
                od = pt.outside_diameter(nps)
            try:
                sec = mdl.Section(od, pt.wall_thickness(nps, sched))
            except ValueError as exc:
                self.write_result(f"단면 계산 실패: {exc}")
                return False
            el.sec = sec
        self.base_size = (choice, sched)
        return True

    def run(self):
        if not self.base:
            return
        if self.resize_sections() is False:
            return
        try:
            model = self.clone_model()
            mdl.apply_supports(model, [dict(s) for s in self.supports])
            t0 = time.perf_counter()
            model, report = ana.analyse_model(model,
                                              {"default": self.conditions()})
            # how long one analysis takes here: the auto placement estimate
            self.last_run_s = time.perf_counter() - t0
        except Exception as exc:                      # noqa: BLE001 - show it
            self.write_result(f"해석 실패: {exc}")
            return
        self.model, self.report = model, report
        self.sync_supports()
        self.rebuild_loop_records()
        self.refresh_list()
        self.fit()
        self.refresh_loop_list()
        self.refresh_ej_list()
        self.redraw()
        self.show_result()

    def show_result(self):
        r = self.report
        if not r:
            return
        st = r["stress_results"]
        sus, exp, hoop = (st["sustained_stress"], st["expansion_stress"],
                          st["hoop_stress"])
        verdict = "PASS" if st["code_compliance"] == "pass" else "FAIL"
        lines = [
            f"판정 {verdict}",
            f"지속 SL {sus['max_value']:.1f} / {sus['allowable']:.1f} MPa "
            f"({sus['ratio']:.2f})  {sus['location']}",
            f"팽창 SE {exp['max_value']:.1f} / {exp['allowable']:.1f} MPa "
            f"({exp['ratio']:.2f})",
            f"원주 Hoop {hoop['max_value']:.1f} / {hoop['allowable']:.1f} MPa "
            f"({hoop['ratio']:.2f})",
        ]
        occ = st.get("occasional_stress") or {}
        if occ.get("modelled"):
            lines.append(f"순간 OCC {occ['max_value']:.1f} / "
                         f"{occ['allowable']:.1f} MPa ({occ['ratio']:.2f})  "
                         f"{occ['case']} {occ['location']}")
        lines += [
            "",
            *self.condition_line(),
            "",
            f"자중 {r['equilibrium']['total_weight_N']:.0f} N · "
            f"잔차 {r['equilibrium']['residual_N']:.3f} N",
        ]
        moves = r["node_displacements"]
        worst = max(moves, key=lambda d: d["magnitude_mm"])
        lines.append(f"최대 변위 {disp_text(worst['magnitude_mm'])} mm "
                     f"({worst['node']})")
        for n, _a, _b, total, thermal in self.ej_travel():
            lines.append(f"EJ{n} 축방향 {total:+.1f} mm "
                         f"({'수축' if total < 0 else '신장'}, "
                         f"열 {thermal:+.1f})")
        lines.append("")
        lines.append("허용응력: " + str(r["material_table"].get("edition", "")))
        for warn in r["warnings"][:3]:
            lines.append("! " + warn)
        self.write_result("\n".join(lines))

    def condition_line(self):
        if not self.report or not self.report["elements"]:
            return []
        e = self.report["elements"][0]
        tag = "설계 기준" if e["basis"] == "design" else "운전 기준"
        out = [f"{tag} {e['analysis_pressure_mpa']:.1f} MPa / "
               f"{e['analysis_t_c']:.0f} °C 로 해석",
               f"입력: 설계 {e['pressure_mpa']:.1f} MPa·"
               f"{e['t_design_c']:.0f} °C / 운전 "
               f"{e['pressure_op_mpa']:.1f} MPa·{e['t_op_c']:.0f} °C"]
        c = self.conditions()
        extra = []
        if c.get("insulation_mm"):
            extra.append(f"보온 {c['insulation_mm']:g} mm")
        if c.get("wind_n_m2") or c.get("wind_z_n_m2") is not None:
            wz = c.get("wind_z_n_m2")
            wz = c["wind_n_m2"] if wz is None else wz
            extra.append(f"풍 X {c.get('wind_n_m2', 0):g} / Z {wz:g} N/m²")
        if c.get("seismic_g") or c.get("seismic_z_g") is not None:
            sz = c.get("seismic_z_g")
            sz = c["seismic_g"] if sz is None else sz
            extra.append(f"지진 X {c.get('seismic_g', 0):g} / Z {sz:g} g")
        if extra:
            out.append(" · ".join(extra))
        return out

    def write_result(self, text):
        self.result.configure(state="normal")
        self.result.delete("1.0", "end")
        self.result.insert("1.0", text)
        self.result.configure(state="disabled")

    # -------------------------------------------------------------- supports
    # --------------------------------------------------------- geometry edits
    def clone_model(self):
        """A working copy: analysis mutates restraints, edits must not."""
        m = mdl.Model()
        m.nodes = [mdl.Node(n.id, tuple(n.pos), n.name, list(n.restraints),
                            list(n.tags),
                            dict(n.spring) if n.spring else None,
                            dict(n.gap), n.mu)
                   for n in self.base.nodes]
        m.elements = [copy.copy(e) for e in self.base.elements]
        m.lines = dict(self.base.lines)
        m.warnings = list(self.base.warnings)
        m.pcf = self.base.pcf
        return m

    def hit_node(self, x, y):
        best = None
        for n in (self.base.nodes if self.base else []):
            p = self.project(n.pos)
            d = math.hypot(p[0] - x, p[1] - y)
            if d <= 11 and (best is None or d < best[0]):
                best = (d, n.id)
        return best[1] if best else None

    def legs(self):
        """[(neighbour node id, leg length)] around the selected node."""
        if self.edit_node is None or not self.base:
            return []
        out, seen = [], set()
        for el in self.base.elements:
            for a, b in ((el.i, el.j), (el.j, el.i)):
                if a == self.edit_node and b not in seen:
                    seen.add(b)
                    out.append((b, math.dist(self.base.nodes[a].pos,
                                             self.base.nodes[b].pos)))
        return out

    def refresh_legs(self):
        legs = self.legs()
        names = [f"{self.base.nodes[b].name} · {L:.0f}" for b, L in legs]
        self.leg_box.configure(values=names)
        if names:
            self.leg_box.current(0)
            self.v_leg.set(names[0])
            self.v_len.set(f"{legs[0][1]:.0f}")
        else:
            self.v_leg.set("")
            self.v_len.set("")
        if self.edit_node is not None and self.base:
            self.edit_label.configure(
                text=f"절점 {self.base.nodes[self.edit_node].name} 선택됨")
        else:
            self.edit_label.configure(text="절점을 클릭해 선택")
        if getattr(self, "loop_hint", None) is not None:
            if legs and self.edit_node is not None and self.base:
                here = self.base.nodes[self.edit_node].name
                there = self.base.nodes[legs[0][0]].name
                self.loop_hint.configure(
                    text=f"루프 절점 {here} · 레그 {there} 방향 "
                         f"({legs[0][1]:.0f} mm)")
            else:
                self.loop_hint.configure(text="루프: 절점 클릭 → 레그 선택")

    def on_node_select(self, nid):
        self.edit_node = nid
        self.sel = None
        self.refresh_list()
        self.refresh_legs()
        self.redraw()

    def on_leg_change(self, _event=None):
        legs = self.legs()
        idx = self.leg_box.current()
        if 0 <= idx < len(legs):
            self.v_len.set(f"{legs[idx][1]:.0f}")

    def selected_leg(self):
        legs = self.legs()
        idx = self.leg_box.current()
        return legs[idx][0] if 0 <= idx < len(legs) else None

    def downstream(self, start, blocked):
        """Nodes that move with `start`, not crossing the fixed leg."""
        keep, stack = set(), [start]
        while stack:
            cur = stack.pop()
            if cur in keep:
                continue
            keep.add(cur)
            for el in self.base.elements:
                for a, b in ((el.i, el.j), (el.j, el.i)):
                    if a == cur and b != blocked:
                        stack.append(b)
        return keep

    def apply_leg_length(self):
        """Stretch the chosen leg: the far side slides along its own axis."""
        if self.edit_node is None or not self.base:
            return
        nb = self.selected_leg()
        if nb is None:
            return
        new = num(self.v_len.get(), 0.0)
        a = self.base.nodes[nb].pos
        b = self.base.nodes[self.edit_node].pos
        old = math.dist(a, b)
        if new < 1.0 or old < 1e-6:
            return
        self.push_geometry()
        u = [(b[k] - a[k]) / old for k in range(3)]
        delta = [u[k] * (new - old) for k in range(3)]
        moved = {nid: tuple(self.base.nodes[nid].pos)
                 for nid in self.downstream(self.edit_node, nb)}
        for nid, pos in moved.items():
            self.base.nodes[nid].pos = tuple(pos[k] + delta[k]
                                             for k in range(3))
        self.shift_supports(moved, delta)
        self.after_edit()

    def shift_supports(self, moved, delta):
        for s in self.supports:
            for pos in moved.values():
                if math.dist(s["at"], pos) < 1.5:
                    s["at"] = [s["at"][k] + delta[k] for k in range(3)]
                    break
        for i, m in enumerate(self.members):
            if any(math.dist(m, pos) < 1.5 for pos in moved.values()):
                self.members[i] = [m[k] + delta[k] for k in range(3)]
        for rec in self.loops:
            if any(math.dist(rec["at"], pos) < 1.5 for pos in moved.values()):
                rec["at"] = [rec["at"][k] + delta[k] for k in range(3)]

    def add_loop(self):
        """Insert a loop on the picked leg (position %), leg fallback."""
        if not self.base:
            return
        width = num(self.v_loop_w.get(), 0.0)      # across, along the leg
        height = num(self.v_loop_h.get(), 0.0)     # loop leg, out of line
        direction = self.v_loop_dir.get()          # up | down | left | right
        if self.edit_node is None:
            self.write_result("루프: 배관선을 클릭해 위치를 표기하거나 "
                              "절점과 레그를 고르세요.")
            return
        nb = self.selected_leg()
        idx = None if nb is None else self.element_between(nb, self.edit_node)
        el = self.base.elements[idx] if idx is not None else None
        if el is None:
            self.write_result("루프: 선택 레그가 한 요소가 아닙니다 "
                              "(인접 절점을 고르세요).")
            return
        length = math.dist(self.base.nodes[el.i].pos,
                           self.base.nodes[el.j].pos)
        if width < 50 or height < 50 or length < width + 100:
            self.write_result("루프: 폭/높이가 너무 크거나 레그가 짧습니다.")
            return
        station = num(self.v_loop_pos.get(), 50.0) / 100.0 * length
        if el.j == self.edit_node:          # station is measured from el.i
            station = length - station
        rec = self.insert_loop(idx, station, width, height, direction)
        if rec:
            self.after_edit(f"루프 {self.loop_type_text(rec['type'])}: "
                            f"폭 {width:.0f} × 높이 {height:.0f} mm"
                            + self.loop_orientation_note(direction,
                                                         rec["type"]))

    def loop_type_text(self, code):
        return dict(LOOP_TYPES).get(code, code)

    def place_loop_at(self, point):
        """Insert a loop where the pipe line was clicked (support style)."""
        if not self.base:
            return
        el = self.element_containing(point)
        if el is None:
            self.write_result("루프: 클릭 지점이 배관 선상에 없습니다.")
            return
        length = math.dist(self.base.nodes[el.i].pos,
                           self.base.nodes[el.j].pos)
        if length < 200:
            self.write_result("루프: 레그가 너무 짧습니다.")
            return
        if self.v_loop_auto.get():
            height, width = self.auto_loop_size(point)
            self.v_loop_h.set(f"{height:.0f}")
            self.v_loop_w.set(f"{width:.0f}")
        else:
            width = num(self.v_loop_w.get(), 0.0)
            height = num(self.v_loop_h.get(), 0.0)
        if width < 50 or height < 50:
            self.write_result("루프: 폭/높이는 50 mm 이상이어야 합니다 "
                              "(적정길이 자동산정을 켜면 계산해 넣습니다).")
            return
        a = self.base.nodes[el.i].pos
        b = self.base.nodes[el.j].pos
        u = [(b[k] - a[k]) / length for k in range(3)]
        station = sum((point[k] - a[k]) * u[k] for k in range(3))
        idx = next(k for k, e in enumerate(self.base.elements) if e is el)
        rec = self.insert_loop(idx, station, width, height,
                               self.v_loop_dir.get())
        if rec:
            note = (getattr(self, "loop_auto_note", "")
                    if self.v_loop_auto.get() else "")
            self.after_edit(f"루프 {self.loop_type_text(rec['type'])} "
                            f"W {width:.0f} × H {height:.0f} mm 추가"
                            + (f"\n적정길이: {note}" if note else "")
                            + self.loop_orientation_note(rec["dir"],
                                                         rec["type"]))

    def loop_orientation_note(self, direction, ltype="U"):
        """Steam / thermal oil want the loop flat; say what a vertical needs."""
        fluid = self.v_fluid.get()
        if ltype == "U6":                     # rises to the upper tier
            return ("\n주의: UP+U 루프는 올라갔다 내려옵니다 — 스팀은 내려오는 "
                    "레그 하부에 드립레그+트랩, 열매유는 상부 벤트가 "
                    "필요합니다.")
        if direction not in ("up", "down"):
            return ""
        if fluid not in LOOP_FLAT_FLUIDS:            # PCF values: say both
            return ("\n주의: 수직 루프는 포켓이 생깁니다 — 스팀이면 하부 "
                    "드립레그+트랩, 열매유면 상부 벤트·하부 드레인이 필요합니다. "
                    "가능하면 좌/우(수평) 루프로 두세요.")
        if fluid == "열매유":
            need = ("상부 벤트(에어 포켓)와 하부 드레인을 두거나 좌/우(수평) "
                    "루프로 바꾸세요.")
        else:
            need = ("루프 하부에 드립레그+스팀트랩을 두거나 좌/우(수평) "
                    "루프로 바꾸세요.")
        return f"\n주의: {fluid} 배관의 수직 루프는 포켓이 생깁니다 — {need}"

    def auto_loop_size(self, point):
        """U-loop size for the straight run that passes through point.

        A U loop serves one straight run: each side grows from its anchor
        (or the elbow that ends the run) toward the loop, and that growth
        bends the loop leg on its side. Each leg H is sized as a guided
        cantilever, L = sqrt(3·E·D·Δ / S_A) (Kellogg "Design of Piping
        Systems"; EPCLand / Engineering ToolBox give the same), with Δ the
        larger side's growth, and the loop is made W = H/2 (Engineering
        ToolBox: offset 2w, width w). Elbows beyond the run take their own
        side's growth as an L-bend and are not counted.
        """
        c = self.conditions()
        t_hot = c["t_design_c"] if c["basis"] == "design" else c["t2_c"]
        grade = c["material"] if c["material"] in pt.MATERIALS else "A106-B"
        mat = pt.MATERIALS[grade]
        od = self.pipe_od_at(point)
        el = self.element_containing(point)
        if el is None:
            self.loop_auto_note = ""
            return 1500.0, 750.0
        a, b = self.base.nodes[el.i].pos, self.base.nodes[el.j].pos
        length = math.dist(a, b) or 1.0
        u = [(b[k] - a[k]) / length for k in range(3)]
        back, why_b = self.straight_run_from(point, el, u, -1)
        fwd, why_f = self.straight_run_from(point, el, u, +1)
        strain = abs(pt.thermal_strain(grade, c["t1_c"], t_hot))
        dl_b, dl_f = strain * back, strain * fwd
        d_leg = max(dl_b, dl_f)
        try:
            sa = (1.25 * pt.allowable(grade, c["t1_c"])
                  + 0.25 * pt.allowable(grade, t_hot))
        except pt.AllowableRangeError:
            sa = 1.25 * pt.allowable(grade, c["t1_c"])
        need = (math.sqrt(3.0 * mat["E_mpa"] * od * d_leg / sa)
                if sa > 0 else 0.0)
        # four LR elbows need room: legs at least 2 × (1.5 D) + a pup
        floor = 4.0 * od
        height = math.ceil(max(need, floor) / 50.0) * 50.0
        width = math.ceil(max(height / 2.0, floor) / 50.0) * 50.0
        # Engineering ToolBox empirical cross-check: w = 0.015 √(ΔL·D) m
        etb_h = 2.0 * 15.0 * math.sqrt((dl_b + dl_f) * od)
        note = (f"직관 런 {back / 1000:.1f} m({why_b}) + "
                f"{fwd / 1000:.1f} m({why_f}), ΔT {t_hot - c['t1_c']:.0f} K, "
                f"ΔL {dl_b:.1f}+{dl_f:.1f} mm, S_A {sa:.0f} MPa → "
                f"레그 H≥{need:.0f} mm, W=H/2 "
                f"(참고 경험식 H≈{etb_h:.0f} mm)")
        if min(dl_b, dl_f) < 0.6 * d_leg and d_leg > 5.0:
            note += " — 루프를 런 중앙으로 옮기면 H가 줄어듭니다"
        self.loop_auto_note = note
        return height, width

    def axial_stop_on(self, p, q):
        """Distance from p to the first anchor / axial stop on segment p→q."""
        seg = math.dist(p, q)
        if seg < 1e-6:
            return None
        d = [(q[k] - p[k]) / seg for k in range(3)]
        best = None
        # a global X / Y / Z stop along this run's own axis holds it axially
        # too (e.g. 가이드 (X축) on a pipe running in X)
        along = {axis for k, axis in enumerate("XYZ") if abs(d[k]) > 0.9}
        for s in self.supports:
            parts = set(mdl.kind_parts(mdl.SUPPORT_KIND.get(s["type"], "")))
            if not ({"ANCHOR", "AXIAL", "AXIAL1"} & parts or along & parts):
                continue
            rel = [s["at"][k] - p[k] for k in range(3)]
            t = sum(rel[k] * d[k] for k in range(3))
            across = math.sqrt(max(0.0, sum(x * x for x in rel) - t * t))
            if across < 2.0 and 1.0 < t <= seg + 1.0:
                best = t if best is None else min(best, t)
        return best

    def straight_run_from(self, point, el, u, sign):
        """(distance, reason) from point along sign·u to where the straight
        run ends: an anchor / axial stop, an elbow, a bellows or an end."""
        nodes = self.base.nodes
        d = [sign * c for c in u]
        a, b = nodes[el.i].pos, nodes[el.j].pos
        ahead = el.j if sum((b[k] - a[k]) * d[k] for k in range(3)) > 0 \
            else el.i
        prev = el.i if ahead == el.j else el.j
        here, dist = list(point), 0.0
        for _guard in range(len(nodes) + 1):
            q = nodes[ahead].pos
            stop = self.axial_stop_on(here, q)
            if stop is not None:
                return dist + stop, "앵커"
            dist += math.dist(here, q)
            step, bellows = None, False
            for n in self.base_neighbours(ahead) - {prev}:
                p = nodes[n].pos
                s = math.dist(p, q)
                if s < 1e-6:
                    continue
                if sum((p[k] - q[k]) / s * d[k] for k in range(3)) > 0.999:
                    idx = self.element_between(ahead, n)
                    if idx is not None and \
                            self.base.elements[idx].kind == "expjt":
                        bellows = True
                    else:
                        step = n
                    break
            if bellows:
                return dist, "익스펜션"
            if step is None:
                ends = len(self.base_neighbours(ahead)) <= 1
                return dist, "끝단" if ends else "엘보"
            here, prev, ahead = list(q), ahead, step
        return dist, "엘보"

    def pipe_od_at(self, point):
        """Outside diameter of the base leg closest to a point."""
        best = None
        for el in self.base.elements if self.base else ():
            a = self.base.nodes[el.i].pos
            b = self.base.nodes[el.j].pos
            length = math.dist(a, b)
            if length < 1e-6:
                continue
            u = [(b[k] - a[k]) / length for k in range(3)]
            t = max(0.0, min(length,
                             sum((point[k] - a[k]) * u[k]
                                 for k in range(3))))
            foot = [a[k] + u[k] * t for k in range(3)]
            gap = math.dist(foot, point)
            if best is None or gap < best[0]:
                best = (gap, el.sec.od)
        return best[1] if best else 114.3

    def loop_shape(self, a, u, off, start, width, height, ltype, lift=0.0):
        """World points of a loop from `start` to `start + width` on the line.

        U : 4 elbows — out H, along W, back H.
        U6: 6 elbows — up `lift`, then the same U flat on the upper level,
            then back down (the rack "3D" loop over the other lines)."""
        def P(s, h, v=0.0):
            return [a[k] + u[k] * s + off[k] * h + (v if k == 2 else 0.0)
                    for k in range(3)]
        if ltype == "U6":
            return [P(start, 0.0), P(start, 0.0, lift),
                    P(start, height, lift), P(start + width, height, lift),
                    P(start + width, 0.0, lift), P(start + width, 0.0)]
        return [P(start, 0.0), P(start, height), P(start + width, height),
                P(start + width, 0.0)]

    def refresh_loop_list(self):
        if not hasattr(self, "loop_list"):
            return
        self.loop_list.delete(0, "end")
        for i, rec in enumerate(self.loops):
            up = (f" ↑{rec.get('lift', 0):.0f}" if rec["type"] == "U6"
                  else "")
            self.loop_list.insert(
                "end", f"L{i + 1}  {rec['type']}({LOOP_ELBOWS.get(rec['type'], 4)}"
                       f"엘보)  {rec['w']:.0f}×{rec['h']:.0f}{up}  "
                       f"{LOOP_DIR_TEXT.get(rec['dir'], '')}")
            if self.loop_sel == i:
                self.loop_list.selection_set(i)
        self.update_loop_count()

    def sync_loop_panel(self, rec):
        """Show the selected loop's type / size / direction in the panel."""
        self.v_loop_type.set(rec["type"] if rec["type"] in dict(LOOP_TYPES)
                             else "U")
        self.v_loop_w.set(f"{rec['w']:.0f}")
        self.v_loop_h.set(f"{rec['h']:.0f}")
        if rec.get("lift"):
            self.v_loop_lift.set(f"{rec['lift']:.0f}")
        self.v_loop_dir.set(rec["dir"])

    def on_select_loop(self, _event=None):
        sel = self.loop_list.curselection()
        if not sel:
            return
        i = sel[0]
        if 0 <= i < len(self.loops):
            rec = self.loops[i]
            self.loop_sel = i
            self.ej_sel = None
            self.sync_loop_panel(rec)
            self.write_result(f"루프 L{i + 1} 선택 — 타입/폭/높이를 고친 뒤 "
                              "[적용], [선택 삭제]로 제거.")
            self.redraw()

    def on_loop_type(self):
        self.live_loop_update()

    def live_loop_update(self, sized=False):
        """Type / direction / size picked in the panel: the selected loop
        follows at once (no [적용] needed); nothing selected = next loop."""
        if self.loop_sel is None or self.loop_sel >= len(self.loops):
            self.redraw()
            return
        rec = self.loops[self.loop_sel]
        if (not sized and rec["type"] == self.v_loop_type.get() and
                rec["dir"] == self.v_loop_dir.get()):
            return
        # a size typed by hand must stick: auto sizing stays out of it;
        # a direction / type change keeps the loop's own size
        if sized:
            self.apply_loop_changes(manual=True)
        else:
            self.apply_loop_changes(keep_size=True)

    def apply_loop_changes(self, keep_size=False, manual=False):
        """Rebuild the selected loop with the type / size in the panel,
        as one undo step."""
        if self.loop_sel is None or self.loop_sel >= len(self.loops):
            self.write_result("적용: 목록이나 도면에서 루프를 먼저 선택하세요.")
            return
        rec = self.loops[self.loop_sel]
        at = list(rec["at"])
        if keep_size:                       # direction / type only
            self.v_loop_w.set(f"{rec['w']:.0f}")
            self.v_loop_h.set(f"{rec['h']:.0f}")
        mark = len(self.geo_undo)
        auto = self.v_loop_auto.get()
        if keep_size or manual:
            self.v_loop_auto.set(False)
        try:
            self.delete_loop(self.loop_sel)
            self.place_loop_at(at)
        finally:
            self.v_loop_auto.set(auto)
        del self.geo_undo[mark + 1:]        # delete + insert = one Ctrl+Z

    # ------------------------------------------- loop vs expansion joint
    def analyse_now(self):
        """(model, report) for the geometry and supports as they stand;
        the screen and the current result are not touched."""
        if self.resize_sections() is False:
            raise ValueError("단면 계산 실패")
        model = self.clone_model()
        mdl.apply_supports(model, [dict(s) for s in self.supports])
        return ana.analyse_model(model, {"default": self.conditions()})

    @staticmethod
    def case_figures(model, report):
        """The numbers the loop / EJ table compares."""
        st = report["stress_results"]
        anchors = [s for s in report["support_schedule"]
                   if "ANCHOR" in s["type"]]
        worst = max((math.sqrt(sum(c * c for c in s["operating_N"]))
                     for s in anchors), default=0.0)
        moves = report["node_displacements"]
        return {
            "verdict": "PASS" if st["code_compliance"] == "pass" else "FAIL",
            "sl": st["sustained_stress"]["ratio"] * 100.0,
            "se": st["expansion_stress"]["ratio"] * 100.0,
            "se_at": st["expansion_stress"].get("location", ""),
            "disp": max((d["magnitude_mm"] for d in moves), default=0.0),
            "anchor": worst,
            "pipe_m": sum(math.dist(model.nodes[e.i].pos,
                                    model.nodes[e.j].pos)
                          for e in model.elements) / 1000.0,
            "elbows": sum(1 for e in model.elements
                          if e.kind == "elbow") // 2,
        }

    # ---- loop ⇄ expansion joint: build either on the same straight run
    def run_axis_at(self, centre):
        """(element, unit vector) of the straight pipe through centre."""
        el = self.element_containing(centre)
        if el is None:
            raise ValueError("그 자리에서 직관을 찾지 못했습니다")
        a, b = self.base.nodes[el.i].pos, self.base.nodes[el.j].pos
        length = math.dist(a, b) or 1.0
        return el, [(b[k] - a[k]) / length for k in range(3)]

    def build_ej_at(self, centre, notes):
        """Bellows centred on the run + EJMA guides + a main anchor at each
        end of its straight run (pressure thrust, EJMA)."""
        el, u = self.run_axis_at(centre)
        od = el.sec.od
        for sign in (-1, 1):
            dist, why = self.straight_run_from(centre, el, u, sign)
            if why == "앵커":
                continue
            back = dist - (LOOP_BEND_R * od + od)
            if back < 300.0:
                continue
            pos = [round(centre[k] + sign * u[k] * back, 1) for k in range(3)]
            self.supports.append({"at": pos, "type": "ANCHOR",
                                  "label": EJ_ANCHOR})
            notes.append(f"주 앵커 추가 {back / 1000:.1f} m "
                         f"({'앞' if sign < 0 else '뒤'}쪽 {why} 앞)")
        keep = self.v_ej_guides.get()
        self.v_ej_guides.set(True)
        try:
            before = sum(1 for e in self.base.elements if e.kind == "expjt")
            self.place_expansion_at(centre)
        finally:
            self.v_ej_guides.set(keep)
        if sum(1 for e in self.base.elements if e.kind == "expjt") == before:
            raise ValueError("이 자리에 익스펜션을 넣을 직관이 부족합니다")

    def build_loop_at(self, centre, notes):
        """U loop centred on the run, auto sized; the EJ's main anchors on
        that run go (a loop wants the run free to grow into it)."""
        el, u = self.run_axis_at(centre)
        gone = []
        for s in list(self.supports):
            if s.get("label") != EJ_ANCHOR:
                continue
            rel = [s["at"][k] - centre[k] for k in range(3)]
            t = sum(rel[k] * u[k] for k in range(3))
            if math.sqrt(max(0.0, sum(c * c for c in rel) - t * t)) < 2.0:
                self.supports.remove(s)
                gone.append(abs(t))
        if gone:
            notes.append(f"EJ용 주 앵커 {len(gone)}개 제거")
        auto = self.v_loop_auto.get()
        self.v_loop_auto.set(True)
        try:
            height, width = self.auto_loop_size(centre)
            self.v_loop_h.set(f"{height:.0f}")
            self.v_loop_w.set(f"{width:.0f}")
            note = self.loop_auto_note
            self.v_loop_auto.set(False)        # the size is set: keep it
            start = [centre[k] - u[k] * width / 2 for k in range(3)]
            count = len(self.loops)
            self.place_loop_at(start)
        finally:
            self.v_loop_auto.set(auto)
        if len(self.loops) == count:
            raise ValueError("이 자리에 루프를 넣을 직관이 부족합니다")
        notes.append(f"루프 적정길이: {note}")

    def selected_centre(self, which):
        """Centre on the run of the selected loop ('loop') or EJ ('ej')."""
        nodes = self.base.nodes
        if which == "loop":
            if self.loop_sel is None or self.loop_sel >= len(self.loops):
                return None
            rec = self.loops[self.loop_sel]
            corners = [nodes[n].pos for n in rec.get("corners")
                       or rec["nodes"]]
            first, last = corners[0], corners[-1]
        else:
            if not self.ej_sel or self.element_between(*self.ej_sel) is None:
                return None
            first, last = (nodes[self.ej_sel[0]].pos,
                           nodes[self.ej_sel[1]].pos)
        return [(first[k] + last[k]) / 2 for k in range(3)]

    def remove_selected(self, which):
        if which == "loop":
            self.delete_loop(self.loop_sel)
        else:
            self.delete_expansion()

    def convert_selected(self, which, centre=None):
        """Turn the selected loop into an EJ, or the EJ into a loop, for
        real (one Ctrl+Z puts it back)."""
        centre = centre or self.selected_centre(which)
        if centre is None:
            self.write_result("변환: 루프나 익스펜션을 먼저 선택하세요.")
            return False
        del self.geo_undo[:-40]
        mark = len(self.geo_undo)
        self.push_geometry()
        notes = []
        try:
            self.remove_selected(which)
            if which == "loop":
                self.build_ej_at(centre, notes)
            else:
                self.build_loop_at(centre, notes)
        except Exception as exc:                # noqa: BLE001 - undo it
            del self.geo_undo[mark + 1:]
            self.undo_geometry()
            self.write_result(f"변환 실패: {exc}")
            return False
        del self.geo_undo[mark + 1:]            # the whole swap = one Ctrl+Z
        target = "익스펜션 조인트" if which == "loop" else "루프"
        self.after_edit(f"{target}(으)로 변환했습니다. " + " · ".join(notes))
        return True

    def compare_selected(self, which):
        """Analyse the selected loop / EJ, then the other on the same run,
        table both and offer to keep either. The model is put back."""
        centre = self.selected_centre(which)
        if centre is None:
            self.write_result("비교: 목록이나 도면에서 "
                              f"{'루프' if which == 'loop' else '익스펜션'}을 "
                              "먼저 선택하세요.")
            return
        keep_model, keep_report = self.model, self.report
        keep_loop, keep_ej = self.loop_sel, self.ej_sel
        del self.geo_undo[:-40]          # room, so the restore index holds
        mark = len(self.geo_undo)
        self.push_geometry()                     # the restore point
        cases, notes = {}, []
        try:
            for step in (0, 1):
                kind = which if step == 0 else ("ej" if which == "loop"
                                                else "loop")
                if step == 1:
                    self.remove_selected(which)
                    (self.build_ej_at if kind == "ej"
                     else self.build_loop_at)(centre, notes)
                m, r = self.analyse_now()
                fig = self.case_figures(m, r)
                self.model, self.report = m, r
                fig["travel"] = max((abs(t[3]) for t in self.ej_travel()),
                                    default=0.0) if kind == "ej" else None
                fig["size"] = self.case_size(kind, centre)
                cases[kind] = fig
        except Exception as exc:            # noqa: BLE001 - say why, restore
            notes.append(f"비교 실패: {exc}")
        finally:
            del self.geo_undo[mark + 1:]
            self.undo_geometry()                 # back exactly as it was
            self.model, self.report = keep_model, keep_report
            self.loop_sel, self.ej_sel = keep_loop, keep_ej
            self.refresh_loop_list()
            self.refresh_ej_list()
            self.redraw()
        if len(cases) < 2:
            self.write_result("\n".join(notes))
            return
        od = self.pipe_od_at(centre)
        dm = 1.15 * od                      # bellows mean dia ≈ 1.15 OD
        thrust = self.conditions()["pressure_mpa"] * math.pi / 4.0 * dm * dm
        self.show_compare_table(which, centre, cases, thrust, dm, notes)

    def case_size(self, kind, centre):
        if kind == "ej":
            return "직관 내 (가이드 4개)"
        best = None
        for rec in self.loops:
            d = math.dist(rec["at"], centre)
            if best is None or d < best[0]:
                best = (d, rec)
        if best is None:
            return "-"
        rec = best[1]
        return (f"루프 {rec['type']} {rec['w']:.0f}×{rec['h']:.0f}"
                + (f" ↑{rec.get('lift', 0):.0f}" if rec["type"] == "U6"
                   else "") + " mm")

    def show_compare_table(self, which, centre, cases, thrust, dm, notes):
        loop, ej = cases["loop"], cases["ej"]
        now = "현재" if which == "loop" else "대안"
        alt = "대안" if which == "loop" else "현재"
        table = [
            ("항목", f"루프 ({now})", f"익스펜션 조인트 ({alt})"),
            ("판정", loop["verdict"], ej["verdict"]),
            ("팽창 SE / SA", f"{loop['se']:.1f} %", f"{ej['se']:.1f} %"),
            ("지속 SL / Sh", f"{loop['sl']:.1f} %", f"{ej['sl']:.1f} %"),
            ("최대 변위", f"{loop['disp']:.1f} mm", f"{ej['disp']:.1f} mm"),
            ("앵커 최대 반력(운전)", f"{loop['anchor']:.0f} N",
             f"{ej['anchor']:.0f} N"),
            ("압력추력 (앵커 추가 부담)", "없음",
             f"≈ {thrust:.0f} N (Dm≈{dm:.0f} mm 가정)"),
            ("EJ 축방향 이동량", "-",
             f"{ej['travel']:.1f} mm" if ej.get("travel") else "-"),
            ("엘보 수 (계통 전체)", f"{loop['elbows']}", f"{ej['elbows']}"),
            ("배관 총길이", f"{loop['pipe_m']:.1f} m", f"{ej['pipe_m']:.1f} m"),
            ("소요 공간", loop["size"], ej["size"]),
            ("유지보수", "없음 (용접 배관)", "벨로우즈 점검·교체 대상"),
        ]
        foot = ("대안은 같은 직관 중앙에 만들어 같은 조건으로 해석했습니다. "
                "EJ 안: 익스펜션 + EJMA 가이드 4D/+14D + 런 끝 주 앵커. "
                "루프 안: 자동산정 U루프, EJ용 주 앵커 제거. "
                "압력추력은 P×π/4×Dm² 추정 — 벤더 유효면적으로 확인.")
        lines = [f"{a:<16} {b:>18}  {c}" for a, b, c in table]
        self.write_result("\n".join(lines + ["", *notes, foot,
                                             "모델은 그대로입니다 — 창에서 "
                                             "선택하면 변환됩니다."]))
        # an older table is hidden, not destroyed: destroying a Toplevel
        # from inside this call crashes Tk (access violation, Python 3.15)
        if getattr(self, "compare_win", None) is not None:
            try:
                self.compare_win.withdraw()
            except tk.TclError:
                pass
        win = tk.Toplevel(self.root)
        win.title("루프 vs 익스펜션 조인트")
        win.configure(bg=BG)
        for r, row in enumerate(table):
            for col, text in enumerate(row):
                head = r == 0 or col == 0
                tk.Label(win, text=text, bg="#131a27" if head else "#0f1522",
                         fg="#e8eef7" if not head else LOOP_C,
                         font=("Segoe UI", 9, "bold" if head else "normal"),
                         anchor="w", padx=10, pady=3).grid(
                             row=r, column=col, sticky="nsew", padx=1, pady=1)
        tk.Label(win, text="\n".join(notes + [foot]), bg=BG, fg=MUTED,
                 justify="left", wraplength=520,
                 font=("Segoe UI", 8)).grid(row=len(table), column=0,
                                            columnspan=3, sticky="w",
                                            padx=10, pady=8)
        row = tk.Frame(win, bg=BG)
        row.grid(row=len(table) + 1, column=0, columnspan=3, sticky="e",
                 padx=10, pady=(0, 10))

        def choose(kind):
            win.withdraw()                    # see above: no destroy here
            if kind == which:
                self.write_result("현재 안을 유지합니다.")
                return
            self.convert_selected(which, centre)

        tk.Button(row, text="루프 채택" + (" (유지)" if which == "loop"
                                            else " (변환)"),
                  relief="flat", bg="#1f3d2b", fg=LOOP_C,
                  command=lambda: choose("loop")).pack(side="left", padx=4)
        tk.Button(row, text="익스펜션 채택" + (" (유지)" if which == "ej"
                                                else " (변환)"),
                  relief="flat", bg="#3a3520", fg=EXPJT_C,
                  command=lambda: choose("ej")).pack(side="left", padx=4)
        self.compare_win = win

    def compare_loop_ej(self):
        self.compare_selected("loop")

    # ------------------------------------------------ spring hanger design
    def spring_supports(self):
        return [s for s in self.supports
                if mdl.support_kind(s["type"]) == "SPRING"]

    def design_hangers(self):
        """Size every spring hanger, show the table, apply on request."""
        springs = self.spring_supports()
        if not springs:
            self.write_result("스프링 행거 선정: 스프링 서포트가 없습니다. 서포트 "
                              "타입을 '스프링 행거'(또는 스프링 서포트)로 두고 "
                              "다시 누르세요.")
            return
        try:
            if self.resize_sections() is False:
                return
            model = self.clone_model()
            mdl.apply_supports(model, [dict(s) for s in self.supports])
            rows = hng.design(model, {"default": self.conditions()})
        except Exception as exc:                  # noqa: BLE001 - show it
            self.write_result(f"스프링 행거 선정 실패: {exc}")
            return
        # which support dict each designed node belongs to
        for r in rows:
            r["support"] = min(springs, key=lambda s: math.dist(
                s["at"], r["position_mm"]))
        self.write_result("스프링 행거 선정 결과\n" + hng.table_text(rows))
        self.show_hanger_table(rows)

    def show_hanger_table(self, rows):
        win = tk.Toplevel(self.root)
        win.title("스프링 행거 선정표")
        win.configure(bg=BG)
        head = ("절점", "판정", "사이즈", "시리즈", "수직이동 mm", "운전하중 N",
                "설치하중 N", "강성 N/mm", "변동률", "작동범위 N")
        for c, text in enumerate(head):
            tk.Label(win, text=text, bg="#131a27", fg="#7fd1ff",
                     font=("Segoe UI", 9, "bold"), padx=8, pady=3).grid(
                         row=0, column=c, sticky="nsew", padx=1, pady=1)
        for r, row in enumerate(rows, 1):
            if row["ok"]:
                cells = (row["node"], "가변 OK", f"{row['size']}",
                         row["series_label"], f"{row['travel_mm']:+.2f}",
                         f"{row['hot_N']:.0f}", f"{row['cold_N']:.0f}",
                         f"{row['k_N_mm']:.1f}",
                         f"{row['variation'] * 100:.1f} %",
                         f"{row['min_N']:.0f}~{row['max_N']:.0f}")
            else:
                cells = (row["node"], "콘스턴트", "-", "-",
                         f"{row['travel_mm']:+.2f}", f"{row['hot_N']:.0f}",
                         "-", "-", "-", row.get("note", ""))
            for c, text in enumerate(cells):
                tk.Label(win, text=text, bg="#0f1522",
                         fg="#e8eef7" if row["ok"] else "#ffb86b",
                         font=("Segoe UI", 9), padx=8, pady=2,
                         anchor="w").grid(row=r, column=c, sticky="nsew",
                                          padx=1, pady=1)
        tk.Label(win, text="운전하중 = 행거를 고정한 자중해석 반력, 수직이동 = "
                           "행거를 그 하중의 힘으로 둔 운전해석 이동(+위). "
                           "설치하중 = 운전하중 + 강성×이동. 카탈로그는 Anvil "
                           "Fig.B-268 형식 근사 — 벤더 하중표로 확인하세요.",
                 bg=BG, fg=MUTED, wraplength=760, justify="left",
                 font=("Segoe UI", 8)).grid(row=len(rows) + 1, column=0,
                                            columnspan=len(head), sticky="w",
                                            padx=8, pady=6)
        bar = tk.Frame(win, bg=BG)
        bar.grid(row=len(rows) + 2, column=0, columnspan=len(head),
                 sticky="e", padx=8, pady=(0, 8))

        def apply():
            win.withdraw()
            self.apply_hangers(rows)

        tk.Button(bar, text="선정값 적용 후 재해석", relief="flat",
                  bg="#1b3346", fg="#7fd1ff", command=apply).pack(side="left")
        tk.Button(bar, text="닫기", relief="flat", bg="#1b2434", fg=MUTED,
                  command=win.withdraw).pack(side="left", padx=(4, 0))
        self.hanger_win = win

    def apply_hangers(self, rows):
        """Rate and installed load into each spring; a spring nothing fits
        becomes a constant-effort hanger. One Ctrl+Z undoes it."""
        self.remember()
        n_var = n_const = 0
        for r in rows:
            s = r.get("support")
            if s is None or s not in self.supports:
                continue
            if r["ok"]:
                s["k"] = round(r["k_N_mm"], 2)
                s["cold"] = round(r["cold_N"], 1)
                s["hanger"] = (f"B-268형 사이즈 {r['size']} {r['series']} "
                               f"/ 운전 {r['hot_N']:.0f} N")
                n_var += 1
            else:
                s["type"] = "CONSTANT-SPRING"
                s.pop("k", None)
                s.pop("cold", None)
                s["hanger"] = f"콘스턴트 / 운전 {r['hot_N']:.0f} N"
                n_const += 1
        self.refresh_list()
        self.run()
        self.write_result(f"스프링 행거 적용: 가변 {n_var}개, 콘스턴트 {n_const}개 "
                          "— 재해석 완료 (Ctrl+Z로 되돌리기)\n\n"
                          + self.result.get("1.0", "end"))

    # ------------------------------------------------- nozzle load table
    def show_nozzle_table(self):
        if not self.report:
            self.run()
        if not self.report:
            return
        tables = self.report.get("nozzle_loads") or []
        if not tables:
            self.write_result("노즐 하중표: 앵커(노즐) 서포트가 없습니다.")
            return
        win = tk.Toplevel(self.root)
        win.title("노즐(앵커) 하중표")
        win.configure(bg=BG)
        head = ("앵커", "하중조건", "FX N", "FY N", "FZ N",
                "MX N·m", "MY N·m", "MZ N·m")
        r = 0
        for c, text in enumerate(head):
            tk.Label(win, text=text, bg="#131a27", fg="#7fd1ff",
                     font=("Segoe UI", 9, "bold"), padx=8, pady=3).grid(
                         row=r, column=c, sticky="nsew", padx=1, pady=1)
        lines = ["노즐(앵커) 하중표 — FX FY FZ (N), MX MY MZ (N·m)"]
        for t in tables:
            for row in t["rows"]:
                r += 1
                cells = (t["node"], row["case"],
                         *[f"{v:.0f}" if k < 3 else f"{v:.1f}"
                           for k, v in enumerate(row["values"])])
                lines.append("  ".join(f"{c:>9}" for c in cells))
                for c, text in enumerate(cells):
                    tk.Label(win, text=text, bg="#0f1522", fg="#e8eef7",
                             font=("Consolas", 9), padx=8, pady=1,
                             anchor="e").grid(row=r, column=c, sticky="nsew",
                                              padx=1, pady=1)
            r += 1
            cells = (t["node"], "MAX",
                     *[f"{g['value']:.0f}/{g['case']}" if k < 3 else
                       f"{g['value']:.1f}/{g['case']}"
                       for k, g in enumerate(t["max"])])
            lines.append("  ".join(f"{c:>9}" for c in cells))
            for c, text in enumerate(cells):
                tk.Label(win, text=text, bg="#1f3d2b", fg="#9cf0b5",
                         font=("Consolas", 9, "bold"), padx=8, pady=2,
                         anchor="e").grid(row=r, column=c, sticky="nsew",
                                          padx=1, pady=1)
        tk.Label(win, text="좌표축은 이 프로그램 기준(Z 위). 노즐을 완전 고정 "
                           "앵커로 본 값이므로 보수적이며, 장비 허용하중(API "
                           "610/NEMA SM23/벤더값)과 비교하세요. EXP(full) = "
                           "OPE − OPE@MDMT.",
                 bg=BG, fg=MUTED, wraplength=760, justify="left",
                 font=("Segoe UI", 8)).grid(row=r + 1, column=0,
                                            columnspan=len(head), sticky="w",
                                            padx=8, pady=6)
        self.write_result("\n".join(lines))
        self.nozzle_win = win

    # ------------------------------------------------------------- valves
    def valve_groups(self):
        """In-line valve assemblies: chains of rigid elements (flange,
        valve, flange) joined through plain two-element nodes.

        [{'els': [idx], 'ends': (n0, n1), 'body': idx, 'weight': kg,
          'length': mm, 'centre': xyz, 'comp': str}] in model order."""
        if not self.base:
            return []
        els = self.base.elements
        deg = {}
        for e in els:
            deg[e.i] = deg.get(e.i, 0) + 1
            deg[e.j] = deg.get(e.j, 0) + 1
        rigid = [k for k, e in enumerate(els) if e.kind == "rigid"]
        by_node = {}
        for k in rigid:
            by_node.setdefault(els[k].i, []).append(k)
            by_node.setdefault(els[k].j, []).append(k)
        seen, groups = set(), []
        for k in rigid:
            if k in seen:
                continue
            chain, todo = [], [k]
            while todo:
                c = todo.pop()
                if c in seen:
                    continue
                seen.add(c)
                chain.append(c)
                for n in (els[c].i, els[c].j):
                    if deg.get(n) == 2:
                        todo += [o for o in by_node.get(n, ()) if o != c]
            count = {}
            for c in chain:
                for n in (els[c].i, els[c].j):
                    count[n] = count.get(n, 0) + 1
            ends = [n for n, v in count.items() if v == 1] or \
                [els[chain[0]].i, els[chain[0]].j]
            p0 = self.base.nodes[ends[0]].pos
            p1 = self.base.nodes[ends[-1]].pos
            body = max(chain, key=lambda c: (
                str(els[c].comp).upper().startswith("VALVE") and
                "FLANGE" not in str(els[c].comp).upper(),
                els[c].weight_kg,
                math.dist(self.base.nodes[els[c].i].pos,
                          self.base.nodes[els[c].j].pos)))
            groups.append({
                "els": chain, "ends": (ends[0], ends[-1]), "body": body,
                "weight": sum(els[c].weight_kg for c in chain),
                "length": math.dist(p0, p1),
                "centre": [(p0[m] + p1[m]) / 2 for m in range(3)],
                "comp": els[body].comp})
        return groups

    def selected_valve(self):
        if self.valve_sel is None:
            return None
        for g in self.valve_groups():
            if math.dist(g["centre"], self.valve_sel) < 2.0:
                return g
        return None

    def toggle_valve(self):
        self.valve_mode = not self.valve_mode
        if self.valve_mode:
            for on, off in ((self.add_mode, self.toggle_add),
                            (self.member_mode, self.toggle_member),
                            (self.loop_mode, self.toggle_loop),
                            (getattr(self, "ej_mode", False),
                             self.toggle_ej)):
                if on:
                    off()
        self.valve_btn.configure(
            bg=ON_BG if self.valve_mode else OFF_BG,
            fg="white" if self.valve_mode else VALVE_C,
            text="클릭 배치 (ESC 종료)" if self.valve_mode else "+ 밸브 추가")
        self.cv.configure(cursor=self.cursor())

    def valve_code(self):
        label = self.v_valve_type.get()
        return next((c for c, (t, _p) in vlv.TYPES.items() if t == label),
                    "GATE")

    def place_valve_at(self, point):
        """Flange + valve + flange centred where the pipe was clicked."""
        if not self.base:
            return
        el = self.element_containing(point)
        if el is None or el.kind != "pipe":
            self.write_result("밸브: 직관 위를 클릭하세요 (엘보·기존 밸브 제외).")
            return
        code, klass = self.valve_code(), int(self.v_valve_class.get() or 150)
        nps = pt.nps_from_od(el.sec.od)
        data = vlv.lookup(code, klass, nps)
        typed = self.v_valve_wt.get().strip()
        weight = num(typed, data["weight"]) if typed else data["weight"]
        flg = self.v_valve_flg.get()
        fy = data["flange_y"] if flg else 0.0
        total = data["face"] + 2 * fy
        a = self.base.nodes[el.i].pos
        b = self.base.nodes[el.j].pos
        length = math.dist(a, b)
        if length < total + 100.0:
            self.write_result(f"밸브: 이 직관({length:.0f} mm)은 밸브 길이 "
                              f"{total:.0f} mm보다 짧습니다.")
            return
        u = [(b[k] - a[k]) / length for k in range(3)]
        t = sum((point[k] - a[k]) * u[k] for k in range(3))
        t0 = min(max(t - total / 2, 50.0), length - total - 50.0)
        stations = ([t0, t0 + fy, t0 + fy + data["face"], t0 + total]
                    if flg else [t0, t0 + data["face"]])
        idx = next(k for k, e in enumerate(self.base.elements) if e is el)
        self.push_geometry()
        gone = self.base.elements.pop(idx)
        od = self.base_od.pop(idx)
        ids = []
        for s in stations:
            nid = len(self.base.nodes)
            self.base.nodes.append(mdl.Node(
                nid, tuple(a[k] + u[k] * s for k in range(3)), f"V{nid}",
                tags=[VALVE_TAG]))
            ids.append(nid)
        comp = vlv.TYPES[code][1]
        parts = ([("FLANGE", data["flange_kg"]), (comp, weight),
                  ("FLANGE", data["flange_kg"])] if flg else [(comp, weight)])
        chain = [gone.i] + ids + [gone.j]
        for k, (i, j) in enumerate(zip(chain, chain[1:])):
            if k == 0 or k == len(chain) - 2:
                self.base.elements.append(mdl.Element(
                    i, j, gone.sec, "pipe", gone.comp, gone.line))
            else:
                name, kg = parts[k - 1]
                self.base.elements.append(mdl.Element(
                    i, j, gone.sec, "rigid", name, gone.line, 1.0, 0.0,
                    True, float(kg)))
            self.base_od.append(od)
        centre = [a[k] + u[k] * (t0 + total / 2) for k in range(3)]
        self.valve_sel = centre
        total_kg = weight + (2 * data["flange_kg"] if flg else 0.0)
        note = (f"밸브 {vlv.TYPES[code][0]} {nps:g}\" {klass}# 추가 — 면간 "
                f"{data['face']:.0f} mm, 밸브 {weight:.1f} kg"
                + (f" + 플랜지 2×{data['flange_kg']:.1f} kg" if flg else "")
                + f" = {total_kg:.1f} kg ({'입력값' if typed else data['source']})")
        if not data["exact"]:
            note += " — 표에 없는 관경: 가장 가까운 값 사용"
        note += self.valve_support_note(centre, total_kg)
        self.after_edit(note)

    def valve_support_note(self, centre, kg):
        """A heavy valve wants a vertical support close by."""
        near = None
        for s in self.supports:
            parts = mdl.kind_parts(mdl.SUPPORT_KIND.get(s["type"], ""))
            if not ({"Z", "ANCHOR", "SPRING"} & set(parts)):
                continue
            d = math.dist(s["at"], centre)
            near = d if near is None else min(near, d)
        if near is None or near > 1500.0:
            where = "없음" if near is None else f"{near / 1000:.1f} m"
            return (f"\n주의: {kg:.0f} kg 밸브 근처 수직 서포트 {where} — "
                    "1.5 m 이내에 서포트를 두는 것을 권장합니다.")
        return ""

    def refresh_valve_list(self):
        if not hasattr(self, "valve_list"):
            return
        self.valve_list.delete(0, "end")
        groups = self.valve_groups()
        sel = self.selected_valve()
        for n, g in enumerate(groups, 1):
            el = self.base.elements[g["body"]]
            nps = pt.nps_from_od(el.sec.od)
            self.valve_list.insert(
                "end", f"V{n} {str(g['comp'])[:11]:<11} {nps:g}\" "
                       f"{g['weight']:.1f}kg L{g['length']:.0f}")
            if sel is not None and sel["ends"] == g["ends"]:
                self.valve_list.selection_set(n - 1)
        self.valve_label.configure(text=f"{len(groups)}개")

    def on_select_valve(self, _event=None):
        sel = self.valve_list.curselection()
        groups = self.valve_groups()
        if sel and sel[0] < len(groups):
            self.select_valve(groups[sel[0]])

    def select_valve(self, group):
        self.valve_sel = list(group["centre"])
        body = self.base.elements[group["body"]]
        self.v_valve_wt.set(f"{body.weight_kg:.1f}")
        self.loop_sel, self.ej_sel = None, None
        self.write_result(f"밸브 선택 — 본체 {body.weight_kg:.1f} kg, 조립 합계 "
                          f"{group['weight']:.1f} kg, 길이 "
                          f"{group['length']:.0f} mm. 무게를 고쳐 [무게 적용], "
                          "Delete로 삭제.")
        self.refresh_valve_list()
        self.redraw()

    def hit_valve(self, x, y):
        for g in self.valve_groups():
            p = self.project(g["centre"])
            if math.hypot(p[0] - x, p[1] - y) <= 12:
                return g
        return None

    def apply_valve_weight(self):
        g = self.selected_valve()
        if g is None:
            self.write_result("무게 적용: 목록이나 도면에서 밸브를 고르세요.")
            return
        kg = num(self.v_valve_wt.get(), -1.0)
        if kg < 0:
            self.write_result("무게 적용: 무게(kg)를 숫자로 입력하세요.")
            return
        self.push_geometry()
        el = self.base.elements[g["body"]]
        old = el.weight_kg
        el.weight_kg = kg
        self.after_edit(f"밸브 본체 무게 {old:.1f} → {kg:.1f} kg"
                        + self.valve_support_note(g["centre"],
                                                  g["weight"] - old + kg))

    def delete_valve(self):
        """Straight pipe back where the selected valve assembly was."""
        g = self.selected_valve()
        if g is None:
            self.write_result("삭제할 밸브를 목록이나 도면에서 고르세요.")
            return
        els = self.base.elements
        inner = set()
        for c in g["els"]:
            inner.update((els[c].i, els[c].j))
        left, right = g["ends"]
        inner -= {left, right}
        # end nodes this program made go too: back to one straight pipe
        for side in ("left", "right"):
            n = left if side == "left" else right
            if VALVE_TAG in (self.base.nodes[n].tags or ()):
                out = [m for m in self.base_neighbours(n) if m not in inner
                       and self.element_between(n, m) not in g["els"]]
                if len(out) == 1 and len(self.base_neighbours(n)) == 2:
                    inner.add(n)
                    if side == "left":
                        left = out[0]
                    else:
                        right = out[0]
        body = els[g["body"]]
        self.push_geometry()
        if inner:
            self.prune_nodes(inner, (left, right, body.sec, body.sec.od,
                                     "PIPE", body.line))
        else:                                   # one rigid element: unstiffen
            idx = g["els"][0]
            e = els[idx]
            els[idx] = mdl.Element(e.i, e.j, e.sec, "pipe", "PIPE", e.line)
        self.valve_sel = None
        self.after_edit("밸브 삭제 — 직관으로 복원")

    def draw_valves(self):
        """Bow-tie on each valve body, bars at its flanges, tagged V1…"""
        cv = self.cv
        sel = self.selected_valve()
        els = self.base.elements if self.base else []
        for n, g in enumerate(self.valve_groups(), 1):
            body = els[g["body"]]
            pa = self.project(self.base.nodes[body.i].pos)
            pb = self.project(self.base.nodes[body.j].pos)
            dx, dy = pb[0] - pa[0], pb[1] - pa[1]
            seg = math.hypot(dx, dy) or 1.0
            ux, uy = dx / seg, dy / seg
            nx, ny = -uy, ux
            half = max(seg / 2, 6.0)
            r = max(6.0, min(18.0, body.sec.od * self.scale * self.zoom * 0.7))
            cx, cy = (pa[0] + pb[0]) / 2, (pa[1] + pb[1]) / 2
            col = "#ffffff" if sel and sel["ends"] == g["ends"] else VALVE_C
            for s in (-1, 1):
                ex, ey = cx + ux * half * s, cy + uy * half * s
                cv.create_polygon(cx, cy, ex + nx * r, ey + ny * r,
                                  ex - nx * r, ey - ny * r, fill=col,
                                  outline="#1b2230")
            for c in g["els"]:
                if c == g["body"]:
                    continue
                e = els[c]
                for nid in (e.i, e.j):
                    if nid in (body.i, body.j):
                        continue
                    p = self.project(self.base.nodes[nid].pos)
                    cv.create_line(p[0] + nx * r * 0.9, p[1] + ny * r * 0.9,
                                   p[0] - nx * r * 0.9, p[1] - ny * r * 0.9,
                                   fill=col, width=3)
            if self.show_sup_text.get():
                cv.create_text(cx + nx * (r + 12), cy + ny * (r + 12),
                               text=f"V{n} {g['weight']:.0f}kg", fill=col,
                               font=self.label_font)

    def delete_selected_loop(self):
        self.delete_loop(self.loop_sel)

    def clear_loops(self):
        while self.loops:
            self.delete_loop(len(self.loops) - 1)
        self.refresh_loop_list()
        self.redraw()

    def loop_lateral(self, at, u):
        """World lateral vector for a loop, kept pointing screen-right."""
        lat = [u[1], -u[0], 0.0]
        size = math.hypot(lat[0], lat[1])
        lat = ([lat[0] / size, lat[1] / size, 0.0] if size > 1e-6
               else [1.0, 0.0, 0.0])
        base = self.project(at)
        q = self.project([at[k] + lat[k] for k in range(3)])
        if q[0] - base[0] < 0:
            lat = [-c for c in lat]
        return lat

    def loop_offset(self, at, u, direction, ltype):
        """Unit vector the loop legs run out along.

        left/right = flat (plan view), up/down = in the vertical plane. The
        UP+U loop always rises first, so its U goes left or right (right
        when up/down is picked); a riser can only loop sideways."""
        lat = self.loop_lateral(at, u)
        if direction == "left":
            return [-c for c in lat]
        if direction == "right" or ltype == "U6" or abs(u[2]) > 0.7:
            return list(lat)
        return [0.0, 0.0, -1.0 if direction == "down" else 1.0]

    def insert_loop(self, idx, station, width, height, direction,
                    ltype=None):
        """Replace element idx with a loop of the chosen type."""
        el = self.base.elements[idx]
        a = self.base.nodes[el.i].pos
        b = self.base.nodes[el.j].pos
        length = math.dist(a, b)
        if length < 1e-6:
            return None
        u = [(b[k] - a[k]) / length for k in range(3)]
        R = LOOP_BEND_R * el.sec.od        # long radius, as PCF elbows default
        clear = R + 50.0                   # a pup between elbow and run end
        width = min(max(width, 2 * R + 50.0),
                    max(2 * R + 50.0, length - 2 * clear))
        height = max(height, 2 * R + 50.0)
        start = min(max(station, clear), max(clear, length - width - clear))
        self.push_geometry()
        ltype = ltype or self.v_loop_type.get()
        if ltype not in dict(LOOP_TYPES) or abs(u[2]) > 0.7:
            ltype = "U"             # a riser only takes the flat 4-elbow U
        lift = (max(num(self.v_loop_lift.get(), 1000.0), 2 * R + 50.0)
                if ltype == "U6" else 0.0)
        off = self.loop_offset(a, u, direction, ltype)
        points = self.loop_shape(a, u, off, start, width, height, ltype,
                                 lift)
        self.base.elements.pop(idx)
        self.base_od.pop(idx)
        self.loop_uid += 1
        tag = f"{LOOP_TAG}{self.loop_uid}"
        made = []

        def new_node(pos, corner=False):
            nid = len(self.base.nodes)
            self.base.nodes.append(mdl.Node(
                nid, tuple(pos), f"L{nid}",
                tags=[tag, LOOP_CORNER] if corner else [tag]))
            made.append(nid)
            return nid

        def add(i, j, kind, normal=None):
            if kind == "elbow":
                self.base.elements.append(mdl.Element(
                    i, j, el.sec, "elbow", "ELBOW", el.line,
                    mdl._sif("elbow", el.sec, R), R, False, 0.0, normal))
            else:
                self.base.elements.append(mdl.Element(
                    i, j, el.sec, "pipe", el.comp, el.line))
            self.base_od.append(self.od_of(el))

        def unit(p, q):
            d = math.dist(p, q) or 1.0
            return [(q[k] - p[k]) / d for k in range(3)]

        # every corner is a real 90° LR elbow: tangent, corner, tangent, so
        # the analysis gets the elbow's SIF and flexibility (B31.3 App. D)
        path = [a] + points + [b]
        prev = el.i
        for k, c in enumerate(points):
            din, dout = unit(path[k], c), unit(c, path[k + 2])
            ta = [c[m] - R * din[m] for m in range(3)]
            tb = [c[m] + R * dout[m] for m in range(3)]
            normal = mdl._plane_normal(ta, c, tb)
            n_ta, n_c, n_tb = new_node(ta), new_node(c, True), new_node(tb)
            add(prev, n_ta, "pipe")
            add(n_ta, n_c, "elbow", normal)
            add(n_c, n_tb, "elbow", normal)
            prev = n_tb
        add(prev, el.j, "pipe")
        rec = {"at": [round(c, 2) for c in points[0]], "type": ltype,
               "w": round(width, 1), "h": round(height, 1),
               "dir": direction, "uid": str(self.loop_uid), "nodes": made,
               "from": el.i, "to": el.j, "sec": el.sec, "lift": lift,
               "od": self.od_of(el), "comp": el.comp, "line": el.line}
        self.loops.append(rec)
        # shoes go on straight pipe just past the elbow, never on the elbow
        # itself (no shoe seats on a bend; an elbow support is a trunnion):
        # a flat loop rests on the rack near its two outer elbows, the UP+U
        # loop on the upper tier near its four top elbows; a vertical loop
        # hangs free
        if off[2] == 0.0:
            gap = R + max(el.sec.od, 100.0)
            spots = ([(1, 2), (2, 1), (3, 4), (4, 3)] if ltype == "U6"
                     else [(1, 0), (2, 3)])
            for ci, toward in spots:
                c, q = points[ci], points[toward]
                d = unit(c, q)
                pos = [c[m] + d[m] * gap for m in range(3)]
                item = {"at": [round(x, 1) for x in pos], "type": "SHOE",
                        "label": LOOP_SHOE}
                if not self._same_support(item):
                    self.supports.append(item)
        self.loop_sel = len(self.loops) - 1
        self.edit_node = prev
        self.refresh_loop_list()
        return rec

    # ------------------------------------------------- more geometry edits
    def element_between(self, a, b):
        return next((k for k, e in enumerate(self.base.elements)
                     if {e.i, e.j} == {a, b}), None)

    def od_of(self, el):
        return el.sec.od

    def push_geometry(self):
        """Snapshot before an edit so 형상 되돌리기 can put it back."""
        self.geo_undo.append((copy.deepcopy(self.base.nodes),
                              copy.deepcopy(self.base.elements),
                              list(self.base_od),
                              [copy.deepcopy(s) for s in self.supports],
                              self.edit_node,
                              [list(m) for m in self.members],
                              [dict(p) for p in self.loops]))
        del self.geo_undo[:-50]

    def undo_geometry(self):
        if not self.geo_undo or not self.base:
            self.write_result("되돌릴 형상 편집이 없습니다.")
            return
        (nodes, elements, od, supports, node, members,
         loops) = self.geo_undo.pop()
        self.base.nodes, self.base.elements = nodes, elements
        self.base_od, self.supports, self.edit_node = od, supports, node
        self.members, self.loops = members, loops
        self.rebuild_loop_records()
        self.update_loop_count()
        self.update_member_count()
        self.refresh_loop_list()
        self.refresh_ej_list()
        self.report = None
        self.after_edit("형상 되돌림")

    def toggle_ej(self):
        """Expansion joint mode: click the pipe line, just like a support."""
        self.ej_mode = not self.ej_mode
        if self.ej_mode and self.loop_mode:
            self.toggle_loop()
        if self.ej_mode and self.member_mode:
            self.toggle_member()
        if self.ej_mode and self.add_mode:
            self.toggle_add()
        if self.ej_mode and getattr(self, "valve_mode", False):
            self.toggle_valve()
        self.ej_btn.configure(
            bg=ON_BG if self.ej_mode else OFF_BG,
            fg="white" if self.ej_mode else EXPJT_C,
            text="클릭 배치 (ESC 종료)" if self.ej_mode
            else "+ 익스펜션 추가")
        self.cv.configure(cursor=self.cursor())

    def place_expansion_at(self, point):
        """Bellows centred on the clicked point, cut into the base leg."""
        if not self.base:
            return
        el = self.element_containing(point)
        if el is None:
            self.write_result("익스펜션: 클릭 지점이 배관 선상에 없습니다.")
            return
        idx = next(k for k, e in enumerate(self.base.elements) if e is el)
        a = self.base.nodes[el.i].pos
        b = self.base.nodes[el.j].pos
        length = math.dist(a, b)
        ej = num(self.v_ej_len.get(), 300.0)
        if ej < 50 or length < ej + 100:
            self.write_result(f"익스펜션: 길이가 레그({length:.0f} mm)보다 "
                              "깁니다.")
            return
        u = ([(b[k] - a[k]) / length for k in range(3)] if length > 1e-9
             else [1.0, 0.0, 0.0])
        t = sum((point[k] - a[k]) * u[k] for k in range(3))
        t1 = min(max(t - ej / 2, 50.0), length - ej - 50.0)
        self.push_geometry()
        gone = self.base.elements.pop(idx)
        od = self.base_od.pop(idx)
        ids = []
        for tt in (t1, t1 + ej):
            nid = len(self.base.nodes)
            self.base.nodes.append(mdl.Node(
                nid, tuple(a[k] + u[k] * tt for k in range(3)),
                f"EJ{nid}"))
            ids.append(nid)
        for i, j, kind in ((gone.i, ids[0], "pipe"),
                           (ids[0], ids[1], "expjt"),
                           (ids[1], gone.j, "pipe")):
            self.base.elements.append(mdl.Element(
                i, j, gone.sec, kind,
                "EXPANSION-JOINT" if kind == "expjt" else gone.comp,
                gone.line))
            self.base_od.append(od)
        self.ej_sel = (ids[0], ids[1])
        note = self.place_ej_guides(self.ej_sel)
        self.after_edit(f"익스펜션 조인트 {ej:.0f} mm 추가 — 해석 시 "
                        f"축방향 유연 요소(expjt)로 반영됩니다.{note}")

    # ------------------------------------------- guides beside a bellows
    # EJMA Standards (10th ed.) C-6 / Fig. C-6.1 "Pipe guide spacing": the
    # 1st guide sits at most 4 pipe diameters from the bellows, the 2nd at
    # most 14 diameters past the 1st; anchors take the pressure thrust.
    EJ_GUIDE_LABELS = ("EJ-G1", "EJ-G2")
    EJ_G1_D, EJ_G2_D = 4.0, 14.0

    @staticmethod
    def ej_bore(el):
        """Nominal bore D (mm, DN) the guide spacing is counted in."""
        nps = pt.nps_from_od(el.sec.od)
        dn = next((d for d, n in pt.DN_NPS.items() if n == nps), None)
        return float(dn) if dn else float(el.sec.od)

    def ej_guide_spots(self, pair):
        """[(label, side_end_node, distance_mm)] the guides belong at."""
        idx = self.element_between(*pair)
        if idx is None:
            return [], 0.0
        D = self.ej_bore(self.base.elements[idx])
        g1 = self.EJ_G1_D * D
        g2 = g1 + self.EJ_G2_D * D
        return [("EJ-G1", g1), ("EJ-G2", g2)], D

    def ej_straight_point(self, end, inner, dist):
        """Point `dist` mm out from bellows node `end`, away from `inner`,
        along the straight run: (point, None), or (None, reach) when an
        elbow, another bellows or an open end comes first."""
        nodes = self.base.nodes
        a, b = nodes[inner].pos, nodes[end].pos
        length = math.dist(a, b) or 1.0
        u = [(b[k] - a[k]) / length for k in range(3)]
        here, prev, done = end, inner, 0.0
        for _guard in range(len(nodes) + 1):
            step = None
            q = nodes[here].pos
            for n in self.base_neighbours(here) - {prev}:
                p = nodes[n].pos
                seg = math.dist(p, q)
                if seg < 1e-6:
                    continue
                if sum((p[k] - q[k]) / seg * u[k] for k in range(3)) > 0.999:
                    idx = self.element_between(here, n)
                    if idx is not None and self.base.elements[idx].kind \
                            not in ("expjt", "elbow"):   # no guide on a bend
                        step = (n, seg)
                    break
            if step is None:
                return None, done
            n, seg = step
            if done + seg >= dist - 1e-6:
                return [q[k] + u[k] * (dist - done) for k in range(3)], None
            done += seg
            prev, here = here, n
        return None, done

    def ej_anchor_before(self, start, pos):
        """An anchor already sits on the pipe between `start` and `pos`."""
        length = math.dist(start, pos)
        if length < 1e-6:
            return False
        u = [(pos[k] - start[k]) / length for k in range(3)]
        for s in self.supports:
            if s["type"] != "ANCHOR":
                continue
            rel = [s["at"][k] - start[k] for k in range(3)]
            t = sum(rel[k] * u[k] for k in range(3))
            across = math.sqrt(max(0.0, sum(c * c for c in rel) - t * t))
            if across < 2.0 and -1.0 <= t < length - 1.0:
                return True
        return False

    def place_ej_guides(self, pair):
        """Guided shoes on both sides of a bellows at the EJMA distances.
        Returns a note for the result line ("" when switched off)."""
        if not self.v_ej_guides.get() or not pair:
            return ""
        spots, D = self.ej_guide_spots(pair)
        if not spots:
            return ""
        i, j = pair
        nodes = self.base.nodes
        made, notes = [], []
        for end, inner in ((i, j), (j, i)):
            start = nodes[end].pos
            for label, dist in spots:
                pos, reach = self.ej_straight_point(end, inner, dist)
                if pos is None:
                    notes.append(f"{label} 직관 부족({reach:.0f}<{dist:.0f})")
                    break
                if self.ej_anchor_before(start, pos):
                    notes.append(f"{label} 생략(앵커가 먼저 있음)")
                    break
                pos = [round(c, 1) for c in pos]
                vertical = abs(pos[2] - start[2]) > 0.9 * dist
                kind = "RISER-GUIDE" if vertical else "GUIDE-REST"
                if any("LATERAL" in mdl.kind_parts(
                        mdl.SUPPORT_KIND.get(s["type"], "")) and
                       math.dist(s["at"], pos) < D / 2
                       for s in self.supports):
                    continue                   # a guide is already there
                self.supports.append({"at": pos, "type": kind,
                                      "label": label})
                made.append(label)
        text = (f"\n가이드 슈 {len(made)}개 자동 배치 (D={D:.0f}: "
                f"1차 {spots[0][1]:.0f} mm, 2차 {spots[1][1]:.0f} mm "
                "— EJMA 4D / +14D)")
        if notes:
            text += "\n  " + ", ".join(notes)
        return text

    def remove_ej_guides(self, pair):
        """Drop the auto guides that belong to this bellows (same run)."""
        spots, D = self.ej_guide_spots(pair)
        if not spots:
            return
        a = self.base.nodes[pair[0]].pos
        b = self.base.nodes[pair[1]].pos
        length = math.dist(a, b) or 1.0
        u = [(b[k] - a[k]) / length for k in range(3)]
        reach = spots[-1][1] + D

        def mine(s):
            if s.get("label") not in self.EJ_GUIDE_LABELS:
                return False
            rel = [s["at"][k] - a[k] for k in range(3)]
            t = sum(rel[k] * u[k] for k in range(3))
            across = math.sqrt(max(0.0, sum(c * c for c in rel) - t * t))
            return across < 2.0 and -reach <= t <= length + reach

        self.supports = [s for s in self.supports if not mine(s)]

    def delete_expansion(self):
        """Replace the selected (or first) bellows with straight pipe."""
        if not self.base:
            return
        idx = None
        for k, el in enumerate(self.base.elements):
            if el.kind != "expjt":
                continue
            if self.ej_sel is None or {el.i, el.j} == set(self.ej_sel):
                idx = k
                break
        if idx is None:
            self.write_result("삭제할 익스펜션을 도면에서 클릭하거나 "
                              "목록에서 고르세요.")
            return
        el = self.base.elements[idx]
        left = [n for n in self.base_neighbours(el.i) if n != el.j]
        right = [n for n in self.base_neighbours(el.j) if n != el.i]
        if len(left) != 1 or len(right) != 1:
            self.write_result("익스펜션 삭제: 양쪽이 직관으로 연결된 경우만 "
                              "지울 수 있습니다.")
            return
        od = self.base_od[idx] if idx < len(self.base_od) else el.sec.od
        self.push_geometry()
        self.remove_ej_guides((el.i, el.j))
        self.prune_nodes({el.i, el.j},
                         (left[0], right[0], el.sec, od, "PIPE", el.line))
        self.ej_sel = None
        self.after_edit("익스펜션 삭제 — 직관으로 복원")

    def clear_expansions(self):
        self.ej_sel = None
        guard = 0
        while self.base and guard < 50:
            guard += 1
            if not any(e.kind == "expjt" for e in self.base.elements):
                break
            self.delete_expansion()
        self.refresh_ej_list()
        self.redraw()

    def prune_nodes(self, remove, join=None):
        """Drop nodes and their elements, renumbering; optionally rejoin."""
        keep = [n for n in self.base.nodes if n.id not in remove]
        remap = {n.id: k for k, n in enumerate(keep)}
        elements, ods = [], []
        for el, od in zip(self.base.elements, self.base_od):
            if el.i in remove or el.j in remove:
                continue
            elements.append(mdl.Element(
                remap[el.i], remap[el.j], el.sec, el.kind, el.comp, el.line,
                el.sif, el.radius, el.rigid, el.weight_kg, el.normal))
            ods.append(od)
        if join is not None:
            i, j, sec, od, comp, line = join
            if i in remap and j in remap and remap[i] != remap[j]:
                elements.append(mdl.Element(remap[i], remap[j], sec, "pipe",
                                            comp, line))
                ods.append(od)
        self.base.nodes = [mdl.Node(k, n.pos, n.name, n.restraints, n.tags,
                                    n.spring, dict(n.gap), n.mu)
                           for k, n in enumerate(keep)]
        self.base.elements, self.base_od = elements, ods
        self.rebuild_loop_records()
        self.edit_node = (remap.get(self.edit_node)
                          if self.edit_node in remap else None)
        self.ej_sel = None
        self.dim_spans = {}

    def refresh_ej_list(self):
        if not hasattr(self, "ej_list"):
            return
        self.ej_list.delete(0, "end")
        travel = {n: total for n, _a, _b, total, _h in self.ej_travel()}
        count = 0
        for el in (self.base.elements if self.base else ()):
            if el.kind != "expjt":
                continue
            count += 1
            length = math.dist(self.base.nodes[el.i].pos,
                               self.base.nodes[el.j].pos)
            note = (f"  Δ {travel[count]:+.1f} mm"
                    if count in travel else "")
            self.ej_list.insert("end", f"EJ{count}  {length:.0f} mm{note}")
            if self.ej_sel and {el.i, el.j} == set(self.ej_sel):
                self.ej_list.selection_clear(0, "end")
                self.ej_list.selection_set(count - 1)
        if hasattr(self, "ej_label"):
            self.ej_label.configure(text=f"{count}개")

    def on_select_ej(self, _event=None):
        sel = self.ej_list.curselection()
        if not sel or not self.base:
            return
        want, count = sel[0] + 1, 0
        for el in self.base.elements:
            if el.kind != "expjt":
                continue
            count += 1
            if count == want:
                self.ej_sel = (el.i, el.j)
                self.loop_sel = None
                self.refresh_loop_list()
                self.write_result(f"익스펜션 EJ{count} 선택 — 파이프를 따라 "
                                  "끌어 이동, [선택 삭제]로 제거.")
                self.redraw()
                return

    def extend_end(self):
        """Add a straight leg from an open end node."""
        if self.edit_node is None or not self.base:
            self.write_result("연장: 끝 절점을 클릭해 선택하세요.")
            return
        mine = [k for k, e in enumerate(self.base.elements)
                if self.edit_node in (e.i, e.j)]
        if len(mine) != 1:
            self.write_result("연장: 끝점(요소 1개만 연결된 절점)을 고르세요.")
            return
        el = self.base.elements[mine[0]]
        here = self.base.nodes[self.edit_node].pos
        other = self.base.nodes[el.j if el.i == self.edit_node else el.i].pos
        length = num(self.v_ext_len.get(), 0.0)
        if length < 10:
            return
        choice = self.v_ext_dir.get()
        if choice in EXTEND_DIRS[1:]:
            u = [0.0, 0.0, 0.0]
            u["XYZ".index(choice[1])] = 1.0 if choice[0] == "+" else -1.0
        else:
            span = math.dist(here, other) or 1.0
            u = [(here[k] - other[k]) / span for k in range(3)]
        self.push_geometry()
        nid = len(self.base.nodes)
        self.base.nodes.append(mdl.Node(
            nid, tuple(here[k] + u[k] * length for k in range(3)), f"E{nid}"))
        self.base.elements.append(mdl.Element(
            self.edit_node, nid, el.sec, "pipe", "PIPE", el.line))
        self.base_od.append(self.base_od[mine[0]]
                            if mine[0] < len(self.base_od) else el.sec.od)
        self.edit_node = nid
        self.fit_view()
        self.fit()
        self.after_edit(f"연장: {choice} {length:.0f} mm")

    def after_edit(self, note="형상 수정됨"):
        self.report = None          # old results no longer match the elements
        self.model = self.clone_model()
        self.rebuild_loop_records()
        self.refresh_list()
        self.refresh_legs()
        self.refresh_loop_list()
        self.refresh_ej_list()
        self.refresh_valve_list()
        self.redraw()
        self.write_result(f"{note} — [해석 실행]을 눌러 다시 계산하세요.")

    def run_optimizer(self):
        """Add / edit / replace supports by the greedy code-check search:
        estimate first and ask, then run with a progress window that can
        stop it (the best set found so far is kept)."""
        if not self.base:
            return
        from stress import optimize as opt
        if self.report is None:
            self.run()                     # the estimate needs one analysis
            if self.report is None:
                return
        disp_limit = num(self.v_disp_limit.get(), 25.0)
        args = dict(mode=self.opt_mode.get(), disp_limit=disp_limit,
                    spacing=self.opt_spacing.get(),
                    grid_mm=num(self.v_grid.get(), 3.0) * 1000.0,
                    members=[list(m) for m in self.members],
                    round_mm=self.round_unit())
        fails, n_stress, n_disp = opt.focus_points(self.report, disp_limit)
        t_full = max(getattr(self, "last_run_s", 2.0), 0.05)
        t_screen = t_full * 0.25            # frictionless screening runs

        def estimate(focus):
            e = opt.estimate_evaluations(
                self.base, [dict(s) for s in self.supports], args["mode"],
                args["spacing"], 10, args["grid_mm"], args["members"],
                args["round_mm"], focus)
            return e, e["full"] * t_full + e["screen"] * t_screen

        choice = self.ask_optimizer(estimate(None), estimate(fails or None),
                                    len(fails), n_stress, n_disp)
        if choice is None:
            self.write_result("자동 배치 취소")
            return
        focus = fails if choice == "fail" else None
        if focus and n_stress:
            # a stress FAIL is the target: the displacement goal (not a code
            # check) must not steer the search away from it
            args["disp_limit"] = 0.0
        try:
            result = self.run_with_progress(
                lambda progress: opt.optimize(
                    self.base, {"default": self.conditions()},
                    [dict(s) for s in self.supports], focus=focus,
                    progress=progress, **args),
                estimate(focus)[1])
        except Exception as exc:                     # noqa: BLE001 - show it
            self.write_result(f"자동 배치 실패: {exc}")
            return
        self.undo_supports = [dict(s) for s in self.supports]
        self.remember()                     # Ctrl+Z takes it back too
        self.supports = result["supports"]
        self.sel = None
        self.run()
        self.show_optimizer(result)

    def ask_optimizer(self, whole, fail_only, fail_count, n_stress=0,
                      n_disp=0):
        """Modal: estimated time for a full / FAIL-area review; returns
        'all', 'fail' or None (NO)."""
        win = tk.Toplevel(self.root)
        win.title("자동 배치 - 예상 시간")
        win.configure(bg="#0f1522", padx=16, pady=12)
        win.transient(self.root)
        win.resizable(False, False)
        answer = {"v": None}
        scope = tk.StringVar(value="fail" if fail_count else "all")

        def text(est):
            (e, secs) = est
            return (f"해석 최대 {e['full'] + e['screen']}회 "
                    f"(후보 비교 {e['screen']} + 확인 {e['full']}) · "
                    f"최대 약 {duration(secs)}")

        tk.Label(win, text="자동 서포트 배치를 진행할까요?", bg="#0f1522",
                 fg="#e8eef7", font=("Segoe UI", 11, "bold")).pack(
                     anchor="w")
        tk.Label(win, text="보통은 모두 PASS가 되거나 더 나아지지 않으면 "
                           "예상보다 일찍 끝납니다.",
                 bg="#0f1522", fg=MUTED).pack(anchor="w", pady=(2, 8))
        where = (f"응력 FAIL {n_stress}곳 주변" if n_stress else
                 f"변위 초과 {n_disp}곳 주변")
        for value, title, est, ok in (
                ("fail", f"FAIL 구간만 검토 ({where}, PASS 구간 서포트는 "
                         f"그대로)", fail_only, fail_count > 0),
                ("all", "전체 검토", whole, True)):
            row = tk.Frame(win, bg="#0f1522")
            row.pack(anchor="w", fill="x", pady=2)
            rb = tk.Radiobutton(row, text=title, variable=scope, value=value,
                                bg="#0f1522", fg="#e8eef7",
                                selectcolor="#131a27",
                                activebackground="#0f1522",
                                state="normal" if ok else "disabled")
            rb.pack(anchor="w")
            tk.Label(row, text="     " + (text(est) if ok else
                                          "현재 FAIL 구간 없음"),
                     bg="#0f1522", fg=DISP_C if ok else MUTED).pack(
                         anchor="w")
        btns = tk.Frame(win, bg="#0f1522")
        btns.pack(anchor="e", pady=(12, 0))

        def close(value):
            answer["v"] = value
            win.destroy()
        tk.Button(btns, text="YES (진행)", width=12, bg="#1f3d2b",
                  fg="#8fd694", relief="flat",
                  command=lambda: close(scope.get())).pack(side="left",
                                                          padx=4)
        tk.Button(btns, text="NO (취소)", width=12, bg="#3a2230",
                  fg="#ff9aa3", relief="flat",
                  command=lambda: close(None)).pack(side="left")
        win.protocol("WM_DELETE_WINDOW", lambda: close(None))
        win.grab_set()
        if getattr(self, "auto_answer", None) is not None:   # tests
            win.after(50, lambda: close(self.auto_answer))
        self.root.wait_window(win)
        return answer["v"]

    def run_with_progress(self, job, expected_s):
        """Run job(progress) with a progress bar, count, time left and a stop
        button; stopping keeps the best result found so far."""
        win = tk.Toplevel(self.root)
        win.title("자동 배치 진행 중")
        win.configure(bg="#0f1522", padx=16, pady=12)
        win.transient(self.root)
        win.resizable(False, False)
        stop = {"v": False}
        title = tk.Label(win, text="자동 서포트 배치 계산 중…", bg="#0f1522",
                         fg="#e8eef7", font=("Segoe UI", 10, "bold"))
        title.pack(anchor="w")
        bar = ttk.Progressbar(win, length=420, mode="determinate",
                              maximum=100)
        bar.pack(pady=(8, 4))
        count = tk.Label(win, text="0 %", bg="#0f1522", fg=DISP_C,
                         font=("Segoe UI", 10, "bold"))
        count.pack(anchor="w")
        step = tk.Label(win, text="", bg="#0f1522", fg=MUTED)
        step.pack(anchor="w")
        tk.Button(win, text="중단 (지금까지 최적 결과 적용)", bg="#3a2230",
                  fg="#ff9aa3", relief="flat",
                  command=lambda: stop.update(v=True)).pack(anchor="e",
                                                           pady=(8, 0))
        win.protocol("WM_DELETE_WINDOW", lambda: stop.update(v=True))
        start = time.perf_counter()

        def progress(done, total, what):
            elapsed = time.perf_counter() - start
            pct = 100.0 * done / max(total, 1)
            # the first runs are the slow full ones: trust the estimate until
            # enough of the quick screening runs have been timed
            if done >= 10:
                left = elapsed / done * (total - done)
            else:
                left = max(expected_s - elapsed, 0.0)
            bar["value"] = pct
            count.configure(text=f"{pct:.0f} %  ·  해석 {done} / {total}회  ·  "
                                 f"경과 {duration(elapsed)}  ·  남은 최대 약 "
                                 f"{duration(left)}")
            step.configure(text=what)
            win.update()
            if getattr(self, "auto_stop_after", None) and \
                    done >= self.auto_stop_after:            # tests
                stop["v"] = True
            return not stop["v"]
        try:
            win.update()
            result = job(progress)
            result["elapsed_s"] = time.perf_counter() - start
            return result
        finally:
            win.destroy()

    def undo_optimizer(self):
        if self.undo_supports is None:
            return
        self.supports = self.undo_supports
        self.undo_supports = None
        self.sel = None
        self.run()

    def on_spacing_change(self):
        mode = self.opt_spacing.get()
        self.grid_box.configure(state="normal" if mode == "grid"
                                else "disabled")
        hint = {"opt": "간격 규칙 없이 응력·변위가 가장 좋아지는 절점에 추가",
                "code": "B31.1 Table 121.5 권장 스팬(물, NPS별)을 넘지 않게 "
                        "수평 배관에 균등 배치 후 보강",
                "grid": "레그 시작점부터 구조물 간격마다만 배치 "
                        "(그 위치에서 슈/가이드 선택)",
                "member": "[+ 부재위치]로 표기한 위치 중에서만 필요한 곳을 "
                          "골라 슈/가이드 배치 "
                          f"(현재 부재 {len(self.members)}개)"}[mode]
        self.span_hint.configure(text=hint)

    def show_optimizer(self, result):
        names = {"keep": "기존서포트 고정 및 최적 서포트 추천",
                 "change": "기존서포트 변경 및 최적 서포트 추천",
                 "ignore": "기존서포트 무시 및 최적 서포트 추천"}
        b, a = result["before"], result["after"]
        scope = "FAIL 구간만" if result.get("focus") else "전체"
        lines = [f"자동 배치: {names.get(result['mode'], result['mode'])} "
                 f"({scope}{', 중단됨' if result.get('stopped') else ''})",
                 f"해석 {result.get('evaluations', 0)}회 · "
                 f"{duration(result.get('elapsed_s', 0.0))}",
                 f"서포트 {result['count_before']}→{result['count_after']}개 · "
                 f"SL {b['SL']:.2f}→{a['SL']:.2f}"
                 f" · SE {b['SE']:.2f}→{a['SE']:.2f}"
                 f" · OCC {b.get('OCC', 0):.2f}→{a.get('OCC', 0):.2f}",
                 f"Hoop {b['hoop']:.2f}→{a['hoop']:.2f} · 변위 "
                 f"{b['disp_mm']:.1f}→{a['disp_mm']:.1f} mm"]
        for step in result["steps"][:8]:
            lines.append("· " + step)
        if not result["steps"] and result.get("score", 0) <= 1.0:
            lines.append("· 바꿀 것이 없습니다 (이미 만족)")
        if a.get("SE", 0) > 1.0:
            lines.append("※ 팽창응력(SE) FAIL은 서포트를 더해도 잘 풀리지 "
                         "않습니다: 루프 추가, 가이드·스톱 위치 조정, 슈 "
                         "들림 방지(SL 기준) 검토")
        elif max(a.get(k, 0) for k in ("SL", "OCC", "hoop")) > 1.0:
            lines.append("※ FAIL이 남았습니다: 전체 검토로 다시 실행하거나 "
                         "서포트 형식(가이드·스톱)을 바꿔 보세요")
        self.write_result("\n".join(lines))

    def save_report(self):
        """Write the CAESAR-style report: .html page or fixed-width text."""
        if not self.report:
            return
        stem = os.path.splitext(self.name or "report")[0]
        path = filedialog.asksaveasfilename(
            title="리포트 저장", defaultextension=".html",
            initialfile=stem + "-report.html",
            filetypes=[("HTML 리포트 (*.html)", "*.html"),
                       ("텍스트 리포트 (*.txt)", "*.txt")])
        if not path:
            return
        repmod.save(path, self.report, self.name or "", self.conditions())
        self.write_result(f"리포트 저장 완료\n{path}")

    def save_pcf(self):
        """Save the edited model: a JSON project (exact), or a PCF export."""
        if not self.base:
            return
        stem = os.path.splitext(self.name or "edited")[0]
        path = filedialog.asksaveasfilename(
            title="저장", defaultextension=".json", initialfile=stem + ".json",
            filetypes=[("프로젝트 (*.json)", "*.json"), ("PCF (*.pcf)", "*.pcf")])
        if not path:
            return
        if path.lower().endswith(".pcf"):
            text = mdl.to_pcf(self.model or self.base, self.supports,
                              project=stem)
            with open(path, "w", encoding="utf-8", newline="\r\n") as fp:
                fp.write(text)
            # line conditions are not PCF data: keep them beside the file,
            # where opening the PCF picks them up again
            side = os.path.splitext(path)[0] + ".conditions.json"
            with open(side, "w", encoding="utf-8") as fp:
                json.dump({"lines": {"default": self.conditions()}}, fp,
                          ensure_ascii=False, indent=1)
            extra = ""
            if self.members or self.loops:
                extra = ("\n부재위치·루프 표시는 PCF에 담기지 않습니다 "
                         "(프로젝트 .json으로 저장하면 보존)")
            self.name = os.path.basename(path)
            self.file_label.configure(text=self.name)
            self.write_result(f"PCF 저장 완료 (엘보·티·밸브 무게·벽두께·서포트 "
                              f"보존)\n{path}\n조건: {os.path.basename(side)}"
                              f"{extra}")
            return
        data = mdl.to_project(self.model or self.base, self.supports,
                              self.conditions(), source=self.name)
        data["members"] = [list(m) for m in self.members]
        data["fluid"] = self.v_fluid.get()
        with open(path, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=1)
        self.name = os.path.basename(path)
        self.file_label.configure(text=self.name)
        self.write_result(f"저장 완료\n{path}")

    def load_project(self, path):
        with open(path, encoding="utf-8") as fp:
            data = json.load(fp)
        model, supports, cond = mdl.from_project(data)
        self.base = model
        self.model = model
        self.base_size = ("PCF", self.v_schedule.get().strip() or "40")
        self.base_od = [el.sec.od for el in model.elements]
        self.supports = supports
        self.members = [list(m) for m in data.get("members", [])]
        self.update_member_count()
        self.text = ""
        self.report = None
        self.sel = None
        self.edit_node = None
        self.name = os.path.basename(path)
        self.file_label.configure(text=self.name)
        self.auto_defaults()
        defaults = self.conditions()
        defaults.update(cond)
        self.apply_conditions(defaults)
        # the saved T/P are authoritative: restore the picker label only
        if data.get("fluid") in FLUID_PRESETS or data.get("fluid") == PCF_FLUID:
            self.v_fluid.set(data["fluid"])
        # the restored schedule may not be published for this bore: refresh the
        # option list and normalise the value (schedule 20 needs NPS 8 or up)
        self.sync_schedule_options()
        self.base_size = (self.v_nps.get(),
                          self.v_schedule.get().strip() or "40")
        self.fit_view()
        self.refresh_list()
        self.refresh_legs()
        self.fit()

    def apply_conditions(self, c):
        fields = (("material", self.v_material), ("schedule", self.v_schedule),
                  ("pressure_mpa", self.v_pressure),
                  ("pressure_op_mpa", self.v_pressure_op),
                  ("t2_c", self.v_t2),
                  ("t_design_c", self.v_t_design),
                  ("t_min_c", self.v_tmin),
                  ("insulation_mm", self.v_ins_mm),
                  ("insulation_density", self.v_ins_density),
                  ("wind_n_m2", self.v_wind),
                  ("seismic_g", self.v_seismic),
                  ("wind_z_n_m2", self.v_wind_z),
                  ("seismic_z_g", self.v_seismic_z),
                  ("f_factor", self.v_f),
                  ("basis", self.v_basis),
                  ("sl_support_state", self.v_sl_state))
        for key, var in fields:
            if c.get(key) is not None:
                value = c[key]
                var.set(f"{value:g}" if isinstance(value, float) else str(value))
        # a load that is given switches its box on; f only when not 1.0
        self.use_wind.set(bool(c.get("wind_n_m2") or c.get("wind_z_n_m2")))
        self.use_seismic.set(bool(c.get("seismic_g") or c.get("seismic_z_g")))
        self.use_f.set(abs(float(c.get("f_factor") or 1.0) - 1.0) > 1e-9)
        if not c.get("insulation_mm"):
            self.v_ins_mat.set("없음")
        self.sync_check_fields()

    def refresh_list(self):
        self.listbox.delete(0, "end")
        for i, s in enumerate(self.supports):
            marks = f" · 갭{s['gap']:g}" if s.get("gap") else ""
            if s.get("mu"):
                marks += f" · μ{s['mu']:g}"
            self.listbox.insert(
                "end", f"S{i + 1:<4} {TYPE_LABEL.get(s['type'], s['type']):<12}"
                       f" ({s['at'][0]:.0f}, {s['at'][1]:.0f}){marks}")
            if i == self.sel:
                self.listbox.selection_set(i)
        self.update_status()

    def update_status(self):
        if not self.model:
            return
        count = len(self.supports)
        self.status.configure(
            text=f"{len(self.model.nodes)} 절점 · {len(self.model.elements)} 요소"
                 f" · 서포트 {count}")

    def node_name(self, at):
        if not self.model:
            return "?"
        near = min(self.model.nodes, key=lambda n: math.dist(n.pos, at))
        if math.dist(near.pos, at) <= 2.0:
            return near.name
        return f"({at[0]:.0f},{at[1]:.0f})"

    def on_select_support(self, _event=None):
        chosen = self.listbox.curselection()
        if not chosen:
            return
        self.sel = chosen[0]
        self.sync_type_widgets()
        self.focus_support(self.sel)

    def focus_support(self, index, steps=6):
        """Glide the view so the support sits in the middle of the canvas;
        a whole-line view is zoomed in enough to tell supports apart."""
        if index is None or index >= len(self.supports):
            return
        at = self.supports[index]["at"]
        # a crowded overview: zoom in (about the support) first
        if self.zoom < 4.0:
            near = min((math.dist(at, s["at"]) for j, s in
                        enumerate(self.supports) if j != index), default=0.0)
            p = self.project(at)
            px = near * self.scale * self.zoom
            if 0 < px < 40:
                target = min(40.0, self.zoom * 40.0 / px)
                self.zoom_at(target / self.zoom, p[0], p[1])
        cw = self.cv.winfo_width() or 800
        ch = self.cv.winfo_height() or 600
        x, y = self.project(at)
        dx, dy = cw / 2 - x, ch / 2 - y
        if math.hypot(dx, dy) < 2:
            self.redraw()
            return
        for k in range(steps):
            self.ox += dx / steps
            self.oy += dy / steps
            self.redraw()
            self.cv.update_idletasks()

    def sync_type_widgets(self):
        if self.sel is None or self.sel >= len(self.supports):
            return
        s = self.supports[self.sel]
        self.v_type.set(TYPE_LABEL.get(s["type"], TYPE_LABEL["SHOE"]))
        self.v_k.set(fmt(s.get("k"), 30.0))
        self.v_cold.set(fmt(s.get("cold"), 0.0))
        self.draw_reference()

    def v_type_code(self):
        label = self.v_type.get()
        return next((t for t in TYPES if TYPE_LABEL[t] == label), "SHOE")

    def on_type_change(self, _event=None):
        self.set_type(self.v_type_code())

    def set_type(self, kind):
        """Change the selected support's type from the combo, buttons or menu."""
        if self.sel is None or self.sel >= len(self.supports):
            # nothing selected: the type is what [+ 추가] will place
            self.v_type.set(TYPE_LABEL[kind])
            self.draw_reference()
            return
        s = self.supports[self.sel]
        if s["type"] != kind:
            self.remember()
            s = self.supports[self.sel]
        s["type"] = kind
        if mdl.has_spring_type(kind):
            s["k"] = num(self.v_k.get(), 30.0)
            s["cold"] = num(self.v_cold.get(), 0.0)
        else:
            s.pop("k", None)
            s.pop("cold", None)
        self.v_type.set(TYPE_LABEL[kind])
        self.draw_reference()
        self.refresh_list()
        self.redraw()

    def on_right_click(self, event):
        # a valve under the cursor: its menu, even while placing valves
        # (a support right beside the valve wins only when it is nearer)
        valve = self.hit_valve(event.x, event.y)
        sup = self.hit_support(event.x, event.y)
        if valve is not None and sup is not None:
            pv = self.project(valve["centre"])
            ps = self.project(self.supports[sup]["at"])
            if (math.hypot(ps[0] - event.x, ps[1] - event.y)
                    < math.hypot(pv[0] - event.x, pv[1] - event.y)):
                valve = None
        if valve is not None and not (self.member_mode or self.add_mode or
                                      self.loop_mode or
                                      getattr(self, "ej_mode", False)):
            self.select_valve(valve)
            menu = tk.Menu(self.root, tearoff=0)
            menu.add_command(
                label=f"밸브 삭제 ({valve['weight']:.0f} kg) — 직관 복원",
                command=self.delete_valve)
            menu.add_command(label="무게 수정 (패널의 무게 kg → 적용)",
                             command=lambda: self.v_valve_wt_entry.focus_set())
            if self.valve_mode:
                menu.add_separator()
                menu.add_command(label="밸브 배치 종료",
                                 command=self.cancel_modes)
            menu.tk_popup(event.x_root, event.y_root)
            return
        if (self.member_mode or self.add_mode or self.loop_mode or
                getattr(self, "ej_mode", False) or
                getattr(self, "valve_mode", False)):
            self.cancel_modes()
            return
        hit = self.hit_support(event.x, event.y)
        if hit is None:
            ej = self.hit_expansion(event.x, event.y)
            if ej is not None:
                el = self.base.elements[ej]
                self.ej_sel = (el.i, el.j)
                menu = tk.Menu(self.root, tearoff=0)
                menu.add_command(label="익스펜션 삭제",
                                 command=self.delete_expansion)
                menu.tk_popup(event.x_root, event.y_root)
                return
            mark = self.hit_loop(event.x, event.y)
            if mark is not None:
                menu = tk.Menu(self.root, tearoff=0)
                menu.add_command(label=f"루프 위치 L{mark + 1} 삭제",
                                 command=lambda m=mark: self.delete_loop(m))
                menu.tk_popup(event.x_root, event.y_root)
                return
            mem = self.hit_member(event.x, event.y)
            if mem is not None:
                menu = tk.Menu(self.root, tearoff=0)
                menu.add_command(label="부재위치 삭제",
                                 command=lambda: self.delete_member(mem))
                menu.add_command(label="여기에 서포트 추가 (" +
                                 TYPE_LABEL[self.v_type_code()] + ")",
                                 command=lambda: self.support_at_member(mem))
                menu.tk_popup(event.x_root, event.y_root)
                return
            self.pipe_menu(event)
            return
        self.sel = hit
        self.sync_type_widgets()
        self.refresh_list()
        self.redraw()
        menu = tk.Menu(self.root, tearoff=0)
        for kind in TYPES:
            menu.add_command(label=TYPE_LABEL[kind],
                             command=lambda k=kind: self.set_type(k))
        menu.add_separator()
        menu.add_command(label="삭제", command=self.delete_support)
        menu.tk_popup(event.x_root, event.y_root)

    def on_spring_edit(self):
        if self.sel is None or self.sel >= len(self.supports):
            return
        s = self.supports[self.sel]
        if not mdl.has_spring_type(s["type"]):
            return
        k = num(self.v_k.get(), 0.0)
        if k > 0:
            s["k"] = k
            s["cold"] = num(self.v_cold.get(), 0.0)

    def delete_support(self):
        if self.sel is None or self.sel >= len(self.supports):
            return
        self.remember()
        self.supports.pop(self.sel)
        self.sel = None
        self.refresh_list()
        self.redraw()

    def toggle_add(self):
        self.add_mode = not self.add_mode
        if self.add_mode and self.member_mode:
            self.toggle_member()
        if self.add_mode and self.loop_mode:
            self.toggle_loop()
        if self.add_mode and getattr(self, "ej_mode", False):
            self.toggle_ej()
        if self.add_mode and getattr(self, "valve_mode", False):
            self.toggle_valve()
        self.add_btn.configure(bg=ON_BG if self.add_mode else OFF_BG,
                               text="클릭 위치에 추가" if self.add_mode
                               else "+ 추가")
        self.cv.configure(cursor=self.cursor())

    def cursor(self):
        if (self.add_mode or self.member_mode or self.loop_mode or
                getattr(self, "ej_mode", False) or
                getattr(self, "valve_mode", False)):
            return "crosshair"
        return ""

    # ------------------------------------------- structural member markers
    def toggle_member(self):
        """Member mode stays on so several positions can be clicked in a row."""
        self.member_mode = not self.member_mode
        if self.member_mode and self.add_mode:
            self.toggle_add()
        if self.member_mode and self.loop_mode:
            self.toggle_loop()
        if self.member_mode and getattr(self, "ej_mode", False):
            self.toggle_ej()
        if self.member_mode and getattr(self, "valve_mode", False):
            self.toggle_valve()
        self.member_btn.configure(bg=ON_BG if self.member_mode else OFF_BG,
                                  fg="white" if self.member_mode
                                  else MEMBER_C,
                                  text="클릭 표기 (ESC/우클릭 종료)"
                                  if self.member_mode else "+ 부재위치")
        self.cv.configure(cursor=self.cursor())

    def update_member_count(self):
        if hasattr(self, "member_label"):
            self.member_label.configure(text=f"{len(self.members)}개")
        if hasattr(self, "span_hint") and self.opt_spacing.get() == "member":
            self.on_spacing_change()

    def hit_member(self, x, y):
        """The marker: its point on the pipe, the steel under it, its tag."""
        best = None
        for i, m in enumerate(self.members):
            p = self.project(m)
            dx, dy = x - p[0], y - p[1]
            on_symbol = abs(dx) <= 20 and -8 <= dy <= 30
            on_tag = abs(dx) <= 24 and 28 <= dy <= 50
            if on_symbol or on_tag:
                d = math.hypot(dx, dy)
                if best is None or d < best[0]:
                    best = (d, i)
        return best[1] if best else None

    def delete_member(self, index):
        if 0 <= index < len(self.members):
            self.members.pop(index)
            self.update_member_count()
            self.redraw()

    def clear_members(self):
        self.members = []
        self.update_member_count()
        self.redraw()

    # --------------------------------------------- expansion loops / joints
    def toggle_loop(self):
        """Loop mode: click pipe line positions where a ㄷ loop should go."""
        self.loop_mode = not self.loop_mode
        if self.loop_mode and self.add_mode:
            self.toggle_add()
        if self.loop_mode and self.member_mode:
            self.toggle_member()
        if self.loop_mode and getattr(self, "ej_mode", False):
            self.toggle_ej()
        if self.loop_mode and getattr(self, "valve_mode", False):
            self.toggle_valve()
        self.loop_btn.configure(
            bg=ON_BG if self.loop_mode else OFF_BG,
            fg="white" if self.loop_mode else LOOP_C,
            text="클릭 배치 (ESC 종료)" if self.loop_mode
            else "+ 루프위치 찍기")
        self.cv.configure(cursor=self.cursor())

    def update_loop_count(self):
        if hasattr(self, "loop_label"):
            self.loop_label.configure(text=f"{len(self.loops)}개")

    def rebuild_loop_records(self):
        """Re-derive every loop record from the base elements.

        Node ids are renumbered whenever geometry is undone or rebuilt, so
        the ids kept in a record can go stale. Each loop node carries a
        LOOP:<uid> tag, so the chain is found again in the elements and the
        record's node list, anchor point and the two end nodes are rewritten
        from what the geometry actually holds now.
        """
        if not self.base or not self.loops:
            return
        by_tag = {}
        for node in self.base.nodes:
            for tag in node.tags or ():
                if isinstance(tag, str) and tag.startswith(LOOP_TAG):
                    by_tag.setdefault(tag[len(LOOP_TAG):], set()).add(node.id)
        adj = {}
        for el in self.base.elements:
            adj.setdefault(el.i, set()).add(el.j)
            adj.setdefault(el.j, set()).add(el.i)
        kept = []
        for rec in self.loops:
            ids = by_tag.get(str(rec.get("uid")))
            if not ids:                       # the geometry is gone
                continue
            ends = sorted(n for n in ids if len(adj.get(n, set()) & ids) == 1)
            order, prev = [], None
            here = ends[0] if ends else min(ids)
            while len(order) < len(ids):
                order.append(here)
                nxt = [n for n in adj.get(here, ())
                       if n in ids and n != prev]
                if not nxt:
                    break
                prev, here = here, nxt[0]
            if len(order) != len(ids):        # not a single chain: leave it
                kept.append(rec)
                continue
            chain = set(order)
            head = [n for n in adj.get(order[0], ()) if n not in chain]
            tail = [n for n in adj.get(order[-1], ()) if n not in chain]
            rec["nodes"] = order
            # the loop sits at its first corner (bend centre) on the run;
            # loops from before the elbows have no corner tag: first node
            corners = [n for n in order
                       if LOOP_CORNER in (self.base.nodes[n].tags or ())]
            rec["corners"] = corners or list(order)
            rec["at"] = [round(c, 2)
                         for c in self.base.nodes[rec["corners"][0]].pos]
            if head:
                rec["from"] = head[0]
            if tail:
                rec["to"] = tail[0]
            kept.append(rec)
        self.loops = kept
        if self.loop_sel is not None and self.loop_sel >= len(self.loops):
            self.loop_sel = None
        self.refresh_loop_list()

    def loop_screen(self, rec):
        """Base point, along/out unit vectors and pixel size of a loop."""
        p = rec["at"]
        u, _od = self.support_pipe(p)
        off = self.loop_offset(p, u, rec["dir"], rec["type"])
        base = self.project(p)

        def direction(v):
            q = self.project([p[k] + v[k] for k in range(3)])
            dx, dy = q[0] - base[0], q[1] - base[1]
            n = math.hypot(dx, dy)
            return (dx / n, dy / n) if n > 1e-9 else (1.0, 0.0)

        span = self.scale * self.zoom
        gain = max(30, min(300, self.loop_sym.get())) / 100.0
        lift = rec.get("lift", 0.0) if rec["type"] == "U6" else 0.0
        return (base, direction(u), direction(off),
                max(rec["w"] * span * gain, LOOP_MIN_PX * gain),
                max(rec["h"] * span * gain, LOOP_MIN_PX * gain),
                direction([0.0, 0.0, 1.0]),
                max(lift * span * gain, LOOP_MIN_PX * gain * 0.5)
                if lift else 0.0)

    @staticmethod
    def loop_poly(ltype, base, e1, e2, sw, sh, e3=(0.0, 0.0), sl=0.0):
        """Screen outline of a loop, matching loop_shape()."""
        def S(t, h, v=0.0):
            return (base[0] + e1[0] * sw * t + e2[0] * sh * h + e3[0] * sl * v,
                    base[1] + e1[1] * sw * t + e2[1] * sh * h + e3[1] * sl * v)
        if ltype == "U6":
            return [S(0, 0), S(0, 0, 1), S(0, 1, 1), S(1, 1, 1), S(1, 0, 1),
                    S(1, 0)]
        return [S(0, 0), S(0, 1), S(1, 1), S(1, 0)]

    def hit_loop(self, x, y):
        """The loop glyph under the pointer, if any."""
        best = None
        for i, rec in enumerate(self.loops):
            base, e1, e2, sw, sh, e3, sl = self.loop_screen(rec)
            pts = self.loop_poly(rec["type"], base, e1, e2, sw, sh, e3, sl)
            xs = [q[0] for q in pts]
            ys = [q[1] for q in pts]
            if (min(xs) - 8 <= x <= max(xs) + 8 and
                    min(ys) - 8 <= y <= max(ys) + 8):
                d = math.hypot(x - base[0], y - base[1])
                if best is None or d < best[0]:
                    best = (d, i)
        return best[1] if best else None

    def hit_expansion(self, x, y):
        """The expansion-joint element under the pointer, if any."""
        for idx, el in enumerate(self.base.elements if self.base else ()):
            if el.kind != "expjt":
                continue
            pa = self.project(self.base.nodes[el.i].pos)
            pb = self.project(self.base.nodes[el.j].pos)
            dx, dy = pb[0] - pa[0], pb[1] - pa[1]
            n2 = dx * dx + dy * dy
            if n2 < 1e-9:
                continue
            t = max(0.0, min(1.0,
                             ((x - pa[0]) * dx + (y - pa[1]) * dy) / n2))
            if math.hypot(pa[0] + dx * t - x, pa[1] + dy * t - y) <= 12:
                return idx
        return None

    def base_neighbours(self, nid):
        out = set()
        for el in self.base.elements:
            if el.i == nid:
                out.add(el.j)
            elif el.j == nid:
                out.add(el.i)
        return out

    def slide_expansion(self, pair, point):
        """Slide a bellows along its own leg, keeping its length."""
        if not pair or len(pair) != 2:
            return False
        ej0, ej1 = pair
        nodes = self.base.nodes
        ej = math.dist(nodes[ej0].pos, nodes[ej1].pos)
        prev_n = self.base_neighbours(ej0) - {ej1}
        next_n = self.base_neighbours(ej1) - {ej0}
        if len(prev_n) != 1 or len(next_n) != 1:
            return False
        A = nodes[next(iter(prev_n))].pos
        B = nodes[next(iter(next_n))].pos
        length = math.dist(A, B)
        if length <= ej + 1.0:
            return False
        u = [(B[k] - A[k]) / length for k in range(3)]
        t = sum((point[k] - A[k]) * u[k] for k in range(3))
        t = max(0.0, min(length - ej, t))
        nodes[ej0].pos = tuple(A[k] + u[k] * t for k in range(3))
        nodes[ej1].pos = tuple(A[k] + u[k] * (t + ej) for k in range(3))
        return True

    def delete_loop(self, index=None):
        """Remove the loop from the list and from the geometry."""
        index = self.loop_sel if index is None else index
        if index is None or not (0 <= index < len(self.loops)):
            self.write_result("삭제할 루프를 목록이나 도면에서 선택하세요.")
            return
        rec = dict(self.loops[index])
        self.push_geometry()
        # its shoes sit on the loop's own pipe: drop those with it
        chain = [self.base.nodes[n].pos for n in rec["nodes"]
                 if n < len(self.base.nodes)]
        self.supports = [s for s in self.supports
                         if not (s.get("label") == LOOP_SHOE and
                                 any(seg_gap(s["at"], p, q) < 2.0
                                     for p, q in zip(chain, chain[1:])))]
        self.loops.pop(index)
        self.loop_sel = None
        self.prune_nodes(set(rec["nodes"]),
                         (rec["from"], rec["to"], rec["sec"], rec["od"],
                          rec.get("comp", "PIPE"), rec.get("line", "")))
        self.after_edit(f"루프 L{index + 1} 삭제 — 직관으로 복원")

    def draw_loops(self):
        """Loop glyph at true scale (never below LOOP_MIN_PX), tagged L1, L2…"""
        cv = self.cv
        for i, rec in enumerate(self.loops):
            base, e1, e2, sw, sh, e3, sl = self.loop_screen(rec)
            pts = self.loop_poly(rec["type"], base, e1, e2, sw, sh, e3, sl)
            col = "#ffffff" if self.loop_sel == i else LOOP_C
            flat = [c for q in pts for c in q]
            if self.loop_sel == i:
                cv.create_line(*flat, fill=col, width=3)
            else:
                cv.create_line(*flat, fill=col, width=2, dash=(6, 3))
            cv.create_oval(base[0] - 3, base[1] - 3, base[0] + 3,
                           base[1] + 3, outline=col, width=2)
            if self.show_sup_text.get():
                lx = (base[0] + e1[0] * sw * 0.5 + e2[0] * (sh + 14)
                      + e3[0] * sl)
                ly = (base[1] + e1[1] * sw * 0.5 + e2[1] * (sh + 14)
                      + e3[1] * sl)
                up = (f" ↑{rec.get('lift', 0):.0f}"
                      if rec["type"] == "U6" else "")
                cv.create_text(lx, ly,
                               text=f"L{i + 1} {rec['type']} "
                                    f"{rec['w']:.0f}×{rec['h']:.0f}{up}",
                               fill=col, font=self.label_bold)

    def support_at_member(self, index):
        m = self.members[index]
        self.remember()
        self.supports.append({"at": [round(c, 1) for c in m],
                              "type": self.context_type(m), "label": "ADD"})
        self.sel = len(self.supports) - 1
        self.sync_type_widgets()
        self.refresh_list()
        self.redraw()

    def draw_members(self):
        """Steel member under the pipe: dashed beam and an I-section, '부재'."""
        cv = self.cv
        dragging = (self.drag or {}).get("member")
        for i, m in enumerate(self.members):
            x, y = self.project(m)
            col = "#ffffff" if i == dragging else MEMBER_C
            cv.create_line(x, y + 2, x, y + 14, fill=col, dash=(2, 2))
            cv.create_line(x - 17, y + 15, x + 17, y + 15, fill=col,
                           width=3, dash=(5, 2))
            cv.create_line(x - 6, y + 19, x + 6, y + 19, fill=col, width=2)
            cv.create_line(x, y + 19, x, y + 26, fill=col, width=2)
            cv.create_line(x - 6, y + 26, x + 6, y + 26, fill=col, width=2)
            cv.create_oval(x - 3, y - 3, x + 3, y + 3, outline=col, width=2)
            if self.show_sup_text.get():
                text = "부재"
                tw = self.label_bold.measure(text)
                th = self.label_bold.metrics("linespace")
                ty = y + 30 + th / 2            # under the steel, centred
                cv.create_rectangle(x - tw / 2 - 4, ty - th / 2 - 1,
                                    x + tw / 2 + 4, ty + th / 2 + 1,
                                    fill="#2a2416", outline=col)
                cv.create_text(x, ty, text=text, fill=MEMBER_LABEL_C,
                               font=self.label_bold)

    # -------------------------------------------------------------- mouse
    def pan_start(self, event):
        self.pan = (event.x, event.y)
        self.cv.configure(cursor="fleur")

    def pan_move(self, event):
        if not self.pan:
            return
        self.ox += event.x - self.pan[0]
        self.oy += event.y - self.pan[1]
        self.pan = (event.x, event.y)
        self.redraw()

    def pan_end(self, _event=None):
        self.pan = None
        self.cv.configure(cursor=self.cursor())

    def on_press(self, event):
        if event.state & 0x0001:                    # Shift + drag pans
            self.pan_start(event)
            return
        if self.loop_mode:
            mark = self.hit_loop(event.x, event.y)
            if mark is not None:                    # click a loop: just select
                self.loop_sel = mark
                self.ej_sel = None
                self.sync_loop_panel(self.loops[mark])
                self.refresh_loop_list()
                self.write_result(f"루프 L{mark + 1} 선택 — Delete 또는 "
                                  "[선택 삭제]로 제거.")
                self.redraw()
                return
            point, dist = self.nearest_pipe(event.x, event.y)
            if point is not None and dist < 220:
                self.place_loop_at(self.snap_on_pipe(point))
            return
        if getattr(self, "ej_mode", False):
            ej = self.hit_expansion(event.x, event.y)
            if ej is not None:
                el = self.base.elements[ej]
                self.ej_sel = (el.i, el.j)
                self.loop_sel = None
                self.refresh_ej_list()
                self.redraw()
                return
            point, dist = self.nearest_pipe(event.x, event.y)
            if point is not None and dist < 220:
                self.place_expansion_at(self.snap_on_pipe(point))
            return
        if getattr(self, "valve_mode", False):
            hit = self.hit_valve(event.x, event.y)
            if hit is not None:                      # click a valve: select
                self.select_valve(hit)
                return
            point, dist = self.nearest_pipe(event.x, event.y)
            if point is not None and dist < 220:
                self.place_valve_at(self.snap_on_pipe(point))
            return
        if self.member_mode:
            mem = self.hit_member(event.x, event.y)
            if mem is not None:                     # grab it: drag to move
                self.drag = {"member": mem, "ghost": None}
                self.redraw()
                return
            point, dist = self.nearest_pipe(event.x, event.y)
            if point is not None and dist < 220:
                self.members.append(self.snap_on_pipe(point))
                self.update_member_count()
                self.redraw()
            return
        dim = self.hit_dimension(event.x, event.y)
        if dim is not None:
            self.dim_sel_span = dim
            self.redraw()
            self.write_result(
                f"치수 선택: {math.dist(dim[0], dim[1]):.0f} mm — "
                "Enter 또는 숫자를 입력하세요.")
            return
        ej = self.hit_expansion(event.x, event.y)
        if ej is not None:
            el = self.base.elements[ej]
            self.ej_sel = (el.i, el.j)
            self.loop_sel = None
            self.push_geometry()
            # its auto guides follow it: lifted now, re-placed on release
            self.remove_ej_guides(self.ej_sel)
            self.drag = {"ej": self.ej_sel, "ghost": None}
            self.write_result("익스펜션 선택 — 파이프를 따라 끌어 위치를 "
                              "옮기세요 (길이는 유지).")
            self.redraw()
            return
        hit = self.hit_support(event.x, event.y)
        if hit is None:
            mark = self.hit_loop(event.x, event.y)
            if mark is not None:
                self.loop_sel = mark
                self.ej_sel = None
                self.sync_loop_panel(self.loops[mark])
                self.refresh_loop_list()
                self.write_result(f"루프 L{mark + 1} 선택 — 타입/치수 변경 후 "
                                  "[적용], Delete로 삭제.")
                self.redraw()
                return
            mem = self.hit_member(event.x, event.y)
            if mem is not None:                     # move a member marker
                self.drag = {"member": mem, "ghost": None}
                self.redraw()
                return
        if hit is not None:
            self.sel = hit
            self.sync_type_widgets()
            self.refresh_list()
            self.drag = {"index": hit, "ghost": None}
            self.redraw()
            return
        if self.add_mode:
            point, dist = self.nearest_pipe(event.x, event.y)
            if point is not None and dist < 220:
                point = self.snap_on_pipe(point)
                self.remember()
                self.supports.append({"at": [round(c, 1) for c in point],
                                      "type": self.context_type(point),
                                      "label": "ADD"})
                self.sel = len(self.supports) - 1
                self.toggle_add()
                self.sync_type_widgets()
                self.refresh_list()
                self.redraw()
            return
        nid = self.hit_node(event.x, event.y)
        if nid is not None:
            self.on_node_select(nid)
            return
        self.sel = None
        self.edit_node = None
        self.dim_sel_span = None
        self.ej_sel = None
        self.loop_sel = None
        self.refresh_legs()
        self.refresh_list()
        self.redraw()

    def on_drag(self, event):
        if self.pan:
            self.pan_move(event)
            return
        if not self.drag:
            return
        point, dist = self.nearest_pipe(event.x, event.y)
        if point is not None and dist < 260:
            point = self.snap_on_pipe(point)
            if "member" in self.drag:               # marker slides along pipe
                self.members[self.drag["member"]] = point
            elif "ej" in self.drag:
                self.slide_expansion(self.drag["ej"], point)
            else:
                self.drag["ghost"] = point
            self.redraw()

    def on_release(self, _event):
        if self.pan:
            self.pan_end()
            return
        if self.drag and "member" in self.drag:
            self.drag = None
            self.redraw()
            return
        if self.drag and "ej" in self.drag:
            note = self.place_ej_guides(self.drag["ej"])
            self.drag = None
            self.after_edit("익스펜션 위치 이동" + note)
            return
        if self.drag and self.drag.get("ghost"):
            self.remember()
            s = self.supports[self.drag["index"]]
            s["at"] = self.snap_on_pipe(self.drag["ghost"])
        self.drag = None
        self.refresh_list()
        self.redraw()

    def on_wheel(self, event):
        self.zoom_at(math.exp(event.delta * 0.0012), event.x, event.y)

    def hit_support(self, x, y):
        for i, s in enumerate(self.supports):
            p = self.project(s["at"])
            if math.hypot(p[0] - x, p[1] - y) <= 11:
                return i
        return None

    def nearest_pipe(self, x, y):
        """Closest point on any projected element: returns (point3d, px)."""
        best = (None, 1e18)
        if not self.model:
            return best
        for el in self.model.elements:
            a = self.model.nodes[el.i].pos
            b = self.model.nodes[el.j].pos
            pa, pb = self.project(a), self.project(b)
            vx, vy = pb[0] - pa[0], pb[1] - pa[1]
            L2 = vx * vx + vy * vy
            if L2 < 1e-9:
                continue
            t = ((x - pa[0]) * vx + (y - pa[1]) * vy) / L2
            t = max(0.05, min(0.95, t))
            qx, qy = pa[0] + t * vx, pa[1] + t * vy
            dist = math.hypot(qx - x, qy - y)
            if dist < best[1]:
                best = ([a[k] + t * (b[k] - a[k]) for k in range(3)], dist)
        return best

    def reset_view(self):
        self.zoom = 1.0
        self.fit()
        self.redraw()

    def zoom_at(self, factor, x=None, y=None):
        """Scale about (x, y) so the model stays under the pointer."""
        if not self.model:
            return
        old = self.zoom
        new = max(0.2, min(40.0, old * factor))
        if abs(new - old) < 1e-9:
            return
        if x is None:
            x = self.cv.winfo_width() / 2
            y = self.cv.winfo_height() / 2
        ratio = new / old
        self.ox = x - (x - self.ox) * ratio
        self.oy = y - (y - self.oy) * ratio
        self.zoom = new
        self.show_zoom()
        self.redraw()

    def on_font_change(self):
        self.dim_font.configure(size=max(5, self.dim_size.get()))
        self.label_font.configure(size=max(5, self.label_size.get()))
        self.size_font.configure(size=max(5, self.dim_size.get()))
        self.label_bold.configure(size=max(5, self.label_size.get()))
        self.disp_font.configure(size=max(5, self.disp_size.get()))
        self.disp_small.configure(size=max(5, self.disp_size.get()))
        self.delta_font.configure(size=max(5, self.delta_size.get()))
        self.redraw()

    def zoom_step(self, direction):
        self.zoom_at(1.25 if direction > 0 else 1 / 1.25)

    def show_zoom(self):
        if hasattr(self, "zoom_label"):
            self.zoom_label.configure(text=f"{self.zoom * 100:.0f} %")

    # -------------------------------------------------------------- projection
    def fit_view(self):
        if not self.model or not self.model.nodes:
            return
        xs = [n.pos[0] for n in self.model.nodes]
        ys = [n.pos[1] for n in self.model.nodes]
        zs = [n.pos[2] for n in self.model.nodes]
        self.center = [(min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2,
                       (min(zs) + max(zs)) / 2]

    def on_canvas_configure(self, _event=None):
        """Resize reframes the drawing, unless the user has zoomed in."""
        if abs(self.zoom - 1.0) < 1e-9:
            self.fit()

    def fit(self):
        """Frame the whole drawing: both axes, centred, zoom back to 100 %."""
        if not self.model or not self.model.nodes:
            return
        width = max(self.cv.winfo_width(), 200)
        height = max(self.cv.winfo_height(), 200)
        corners = self.project_raw()
        if not corners:
            return
        x0 = min(p[0] for p in corners)
        x1 = max(p[0] for p in corners)
        y0 = min(p[1] for p in corners)
        y1 = max(p[1] for p in corners)
        # leave room for dimension text, labels and support markers
        mx = min(60.0, width * 0.12)
        my = min(48.0, height * 0.12)
        span_x = max(x1 - x0, 1e-6)
        span_y = max(y1 - y0, 1e-6)
        self.scale = min((width - 2 * mx) / span_x,
                         (height - 2 * my) / span_y)
        self.zoom = 1.0
        # centre the drawing's own bounding box, not the model origin
        self.ox = width / 2 - (x0 + x1) / 2 * self.scale
        self.oy = height / 2 - (y0 + y1) / 2 * self.scale
        self.show_zoom()
        self.redraw()

    def project_raw(self):
        out = []
        a, b = YAW, PITCH
        for n in self.model.nodes:
            x = n.pos[0] - self.center[0]
            y = n.pos[1] - self.center[1]
            z = n.pos[2] - self.center[2]
            ex = x * math.cos(a) + y * math.sin(a)
            ey = -x * math.sin(a) + y * math.cos(a)
            out.append((ex, -(z * math.cos(b) - ey * math.sin(b))))
        return out

    def project(self, p):
        a, b = YAW, PITCH
        x = p[0] - self.center[0]
        y = p[1] - self.center[1]
        z = p[2] - self.center[2]
        ex = x * math.cos(a) + y * math.sin(a)
        ey = -x * math.sin(a) + y * math.cos(a)
        s = self.scale * self.zoom
        return (self.ox + ex * s, self.oy - (z * math.cos(b) - ey * math.sin(b)) * s)

    # -------------------------------------------------------------- drawing
    def element_color(self, index):
        if not self.report:
            return PIPE_IDLE
        ratios = self.report["elements"]
        if index >= len(ratios):
            return PIPE_IDLE
        ends = ratios[index]["ends"]
        worst = max(max(e["SL_ratio"], e["SE_ratio"]) for e in ends)
        return stress_color(worst * 100.0)

    def on_view_change(self):
        """A view or overlay button: stress %, displacement, ΔL and arrows
        all come from the analysis, so without a current result run it first
        (after an edit the old result was cleared on purpose)."""
        if self.report is None and self.base:
            self.run()
            if self.report is not None:
                return                      # run() redrew with the result
        self.redraw()

    def redraw(self):
        cv = self.cv
        self.close_dim_editor()     # a redraw cancels a pending dimension edit
        cv.delete("all")
        if not self.model:
            return
        self._occupied = []          # screen boxes already holding a symbol/text
        self._labels_skipped = 0
        # keep text out from under the legend, the axis triad and the notes
        cw, ch = self.cv.winfo_width(), self.cv.winfo_height()
        legend_h = {"disp": 88, "both": 178}.get(self.view_mode.get(), 132)
        self._occupy((cw - 158 - 18, 10, cw - 10, 14 + legend_h + 4))
        if self.show_axes.get():
            self._occupy((6, ch - 120, 106, ch))
        self._occupy((6, 4, 330, 40))
        self.draw_grid()
        self.draw_pipes()
        self.draw_expansion_joints()
        self.disp_vec = {}
        showing_disp = self.view_mode.get() in ("disp", "both")
        if showing_disp and self.report:
            self.draw_displacement()
        self.draw_members()
        self.draw_loops()
        self.draw_valves()
        # supports before dimensions: their symbols and labels win a collision;
        # then verdict, movement values and ΔL, then dimensions where room is
        self.draw_supports()
        self.draw_support_marks()
        if not self.report:
            # no current result (just opened, or edited since): say why the
            # stress colours, movements and ΔL are not there
            cw = cv.winfo_width()
            cv.create_rectangle(cw / 2 - 230, 10, cw / 2 + 230, 62,
                                fill="#0f1522", outline="#f5a524", width=2)
            cv.create_text(cw / 2, 24, text="해석 결과 없음",
                           fill="#f5a524", font=("Segoe UI", 12, "bold"))
            cv.create_text(cw / 2, 46, text="[해석 실행]을 누르면 응력 %·변위·"
                                            "ΔL·PASS/FAIL이 표시됩니다",
                           fill="#e8eef7", font=("Segoe UI", 9))
        if self.report:
            self.draw_verdict()
            # each overlay has its own toggle and works in every view mode
            if self.show_disp_vals.get():
                self.draw_displacement_labels()
            if self.show_axial.get():
                self.draw_axial_extension(self.disp_vec or
                                          self.displacement_vectors())
        if self.show_dims.get():
            self.draw_dimensions()
        if self._labels_skipped:
            self.cv.create_text(12, 28, anchor="nw", fill=MUTED,
                                text=f"겹쳐서 숨긴 서포트 라벨 "
                                     f"{self._labels_skipped}개 (확대하면 표시)",
                                font=("Segoe UI", 8))
        if self.edit_node is not None and self.base:
            p = self.project(self.base.nodes[self.edit_node].pos)
            cv.create_rectangle(p[0] - 6, p[1] - 6, p[0] + 6, p[1] + 6,
                                outline="#8fd694", width=2, dash=(2, 2))
        if self.drag and self.drag.get("ghost"):
            p = self.project(self.drag["ghost"])
            cv.create_line(p[0] - 7, p[1], p[0] + 7, p[1], fill=SEL_C)
            cv.create_line(p[0], p[1] - 7, p[0], p[1] + 7, fill=SEL_C)
        self.draw_legend()
        if self.show_axes.get():
            self.draw_axes()

    def draw_axes(self):
        """X / Y / Z triad in the lower-left corner, in the drawing's view."""
        cv = self.cv
        ox, oy = 56, self.cv.winfo_height() - 70
        a, b = YAW, PITCH
        cv.create_oval(ox - 44, oy - 44, ox + 44, oy + 44, fill="#0f1522",
                       outline="#1d2740")
        for k, axis in enumerate("XYZ"):
            v = [0.0, 0.0, 0.0]
            v[k] = 1.0
            ex = v[0] * math.cos(a) + v[1] * math.sin(a)
            ey = -v[0] * math.sin(a) + v[1] * math.cos(a)
            sx, sy = ex, -(v[2] * math.cos(b) - ey * math.sin(b))
            size = math.hypot(sx, sy)
            if size < 0.15:                       # axis points at the viewer
                cv.create_oval(ox - 4, oy - 4, ox + 4, oy + 4,
                               outline=AXIS_C[axis], width=2)
                cv.create_text(ox + 9, oy - 9, text=axis,
                               fill=AXIS_C[axis], font=("Segoe UI", 9, "bold"))
                continue
            L = 32.0
            tip = (ox + sx * L, oy + sy * L)
            cv.create_line(ox, oy, *tip, fill=AXIS_C[axis], width=2,
                           arrow="last", arrowshape=(8, 9, 3))
            cv.create_text(tip[0] + sx / size * 9, tip[1] + sy / size * 9,
                           text=axis, fill=AXIS_C[axis],
                           font=("Segoe UI", 9, "bold"))
        cv.create_text(ox, oy + 52, text="+Z 위 · +Y 북", fill=MUTED,
                       font=("Segoe UI", 7))

    def ej_travel(self):
        """[(n, start, end, total_mm, thermal_mm)] for every bellows.

        The axial part of the relative nodal displacement is the travel the
        bellows actually takes; negative means it is being compressed.
        """
        out = []
        if not self.report or not self.model:
            return out
        moves = {d["node"]: d for d in self.report["node_displacements"]}
        count = 0
        for el in self.model.elements:
            if el.kind != "expjt":
                continue
            count += 1
            a, b = self.model.nodes[el.i], self.model.nodes[el.j]
            da, db = moves.get(a.name), moves.get(b.name)
            if not da or not db:
                continue
            length = math.dist(a.pos, b.pos) or 1.0
            u = [(b.pos[k] - a.pos[k]) / length for k in range(3)]

            def along(d):
                return sum((d["sustained_mm"][k] + d["thermal_mm"][k]) * u[k]
                           for k in range(3))

            def heat(d):
                return sum(d["thermal_mm"][k] * u[k] for k in range(3))
            out.append((count, a.pos, b.pos, along(db) - along(da),
                        heat(db) - heat(da)))
        return out

    def draw_expansion_joints(self):
        """Bellows: zig-zag across the pipe in yellow, tagged EJ."""
        if not self.model:
            return
        span = self.scale * self.zoom
        travel_map = {n: total for n, _a, _b, total, _t in self.ej_travel()}
        count = 0
        for el in self.model.elements:
            if el.kind != "expjt":
                continue
            count += 1
            pa = self.project(self.model.nodes[el.i].pos)
            pb = self.project(self.model.nodes[el.j].pos)
            dx, dy = pb[0] - pa[0], pb[1] - pa[1]
            seg = math.hypot(dx, dy)
            if seg < 1e-6:
                continue
            ux, uy = dx / seg, dy / seg
            nx, ny = -uy, ux
            half = max(7.0, el.sec.od * span * 0.75)
            pts = []
            folds = 8
            for i in range(folds + 1):
                t = i / folds
                side = half if i % 2 else -half
                pts += [pa[0] + dx * t + nx * side, pa[1] + dy * t + ny * side]
            item = self.cv.create_line(*pts, fill=EXPJT_C, width=2)
            if self.ej_sel and {el.i, el.j} == set(self.ej_sel):
                bb = self.cv.bbox(item)
                if bb:
                    self.cv.create_rectangle(bb[0] - 3, bb[1] - 3,
                                             bb[2] + 3, bb[3] + 3,
                                             outline=SEL_C, dash=(2, 2))
            mx, my = (pa[0] + pb[0]) / 2, (pa[1] + pb[1]) / 2
            travel = travel_map.get(count)
            label = "EJ" if travel is None else f"EJ {travel:+.1f} mm"
            self.cv.create_text(mx + nx * (half + 10), my + ny * (half + 10),
                                text=label, fill=EXPJT_C,
                                font=("Segoe UI", 8, "bold"))

    def draw_pipes(self):
        """Pipes as lines, or as shaded tubes sized by the real outside diameter."""
        pipes = []
        for index, el in enumerate(self.model.elements):
            a = self.model.nodes[el.i].pos
            b = self.model.nodes[el.j].pos
            colour = (PALE if self.view_mode.get() == "disp"
                      else self.element_color(index))
            pipes.append((el, self.project(a), self.project(b), colour,
                          self.depth(a) + self.depth(b)))
        if not self.solid.get():
            for _el, pa, pb, colour, _d in pipes:
                self.cv.create_line(*pa, *pb, fill=colour, width=2,
                                    capstyle="round")
            return
        span = self.scale * self.zoom
        alpha = self.transparency()
        for el, pa, pb, colour, _d in sorted(pipes, key=lambda t: t[4]):
            self.draw_tube(pa, pb, max(2.0, el.sec.od * span), colour, alpha)
        if alpha > 0:       # see-through tubes: keep the centreline readable
            for _el, pa, pb, colour, _d in pipes:
                self.cv.create_line(*pa, *pb, fill=colour, width=1)

    def transparency(self):
        """0 = opaque, 1 = fully see-through (Tk has no alpha: blend to BG)."""
        try:
            value = float(self.v_alpha.get())
        except (tk.TclError, ValueError):
            value = 0.0
        return max(0.0, min(100.0, value)) / 100.0

    def draw_tube(self, pa, pb, width, colour, alpha=0.0):
        cv = self.cv
        dx, dy = pb[0] - pa[0], pb[1] - pa[1]
        length = math.hypot(dx, dy)
        dark = mix(colour, "#000000", 0.35)
        fill = colour
        if alpha > 0:
            fill = mix(colour, BG, alpha * 0.92)
            dark = mix(dark, BG, alpha * 0.6)
            if alpha >= 0.999:
                fill = ""                         # outline only
        if length < 1e-6:
            cv.create_oval(pa[0] - width / 2, pa[1] - width / 2,
                           pa[0] + width / 2, pa[1] + width / 2,
                           fill=fill, outline=dark)
            return
        nx, ny = -dy / length * width / 2, dx / length * width / 2
        cv.create_polygon(pa[0] + nx, pa[1] + ny, pb[0] + nx, pb[1] + ny,
                          pb[0] - nx, pb[1] - ny, pa[0] - nx, pa[1] - ny,
                          fill=fill, outline=dark)
        if alpha < 0.5:
            for end in (pa, pb):                  # round joints at bends
                cv.create_oval(end[0] - width / 2, end[1] - width / 2,
                               end[0] + width / 2, end[1] + width / 2,
                               fill=fill, outline=dark)
        if width >= 5 and alpha < 0.999:          # specular band
            colour = mix(colour, BG, alpha * 0.85)
            ux, uy = -dy / length, dx / length
            shift, band = -0.26 * width, width * 0.34
            cv.create_line(pa[0] + ux * (shift + band),
                           pa[1] + uy * (shift + band),
                           pb[0] + ux * (shift + band),
                           pb[1] + uy * (shift + band),
                           fill=mix(colour, "#ffffff", 0.55),
                           width=max(1.0, band), capstyle="round")

    def depth(self, p):
        a, b = YAW, PITCH
        x, y, z = (p[k] - self.center[k] for k in range(3))
        ey = -x * math.sin(a) + y * math.cos(a)
        return ey * math.cos(b) + z * math.sin(b)

    def draw_grid(self):
        width = self.cv.winfo_width()
        height = self.cv.winfo_height()
        for x in range(0, width, 40):
            self.cv.create_line(x, 0, x, height, fill=GRID)
        for y in range(0, height, 40):
            self.cv.create_line(0, y, width, y, fill=GRID)

    # ------------------------------------------------------------ dimensions
    def dimension_groups(self):
        """Collinear connected elements: one drafting leg each (spoolyard)."""
        groups = []
        if not self.model:
            return groups

        def key_of(a, b):
            length = math.dist(a, b) or 1.0
            u = [(b[k] - a[k]) / length for k in range(3)]
            for c in u:
                if abs(c) > 1e-6:
                    if c < 0:
                        u = [-x for x in u]
                    break
            return tuple(round(c, 3) for c in u)

        for el in self.model.elements:
            a = self.model.nodes[el.i].pos
            b = self.model.nodes[el.j].pos
            if math.dist(a, b) < 0.5:
                continue
            key = key_of(a, b)
            for group in groups:
                if (group["key"] == key and
                        (el.i in group["nodes"] or el.j in group["nodes"])):
                    group["els"].append(el)
                    group["nodes"].update((el.i, el.j))
                    break
            else:
                groups.append({"key": key, "els": [el],
                               "nodes": {el.i, el.j}})
        return groups

    def draw_dimensions(self):
        """Leg chains broken at supports, ticks at every station, boxed text."""
        cv = self.cv
        font = self.dim_font
        sizes = {}
        skipped = 0
        self.dim_spans = {}          # items change on every redraw
        adj = self.base_adjacency() if self.base else None
        for group in self.dimension_groups():
            origin = self.model.nodes[group["els"][0].i].pos
            u = group["key"]
            t_vals = []
            t_of_node = {}          # station -> node id, so edits need no search
            for node_id in group["nodes"]:
                p = self.model.nodes[node_id].pos
                t = sum((p[k] - origin[k]) * u[k] for k in range(3))
                t_vals.append(t)
                t_of_node.setdefault(round(t, 1), node_id)
            t0, t1 = min(t_vals), max(t_vals)
            stations = {round(t0, 1), round(t1, 1)}
            for s in self.supports:
                rel = [s["at"][k] - origin[k] for k in range(3)]
                t = sum(rel[k] * u[k] for k in range(3))
                across = math.sqrt(max(0.0, sum(c * c for c in rel) - t * t))
                if across < 2.0 and t0 + 1.0 < t < t1 - 1.0:
                    stations.add(round(t, 1))
            ej_t = set()                # bellows ends and their auto guides
            for el in group["els"]:     # bellows ends: EJ length + guide gaps
                if el.kind != "expjt":
                    continue
                for nid in (el.i, el.j):
                    p = self.model.nodes[nid].pos
                    t = round(sum((p[k] - origin[k]) * u[k]
                                  for k in range(3)), 1)
                    stations.add(t)
                    ej_t.add(t)
            if ej_t:
                for s in self.supports:
                    if s.get("label") not in self.EJ_GUIDE_LABELS:
                        continue
                    rel = [s["at"][k] - origin[k] for k in range(3)]
                    t = sum(rel[k] * u[k] for k in range(3))
                    across = math.sqrt(max(0.0,
                                           sum(c * c for c in rel) - t * t))
                    if across < 2.0:
                        ej_t.add(round(t, 1))
            for m in self.members:              # member positions get DIMs too
                rel = [m[k] - origin[k] for k in range(3)]
                t = sum(rel[k] * u[k] for k in range(3))
                across = math.sqrt(max(0.0, sum(c * c for c in rel) - t * t))
                if across < 2.0 and t0 + 1.0 < t < t1 - 1.0:
                    stations.add(round(t, 1))
            ordered = sorted(stations)
            for ta, tb in zip(ordered, ordered[1:]):
                if tb - ta < 1.0:
                    continue
                wa = [origin[k] + u[k] * ta for k in range(3)]
                wb = [origin[k] + u[k] * tb for k in range(3)]
                span = (wa, wb, u, t_of_node.get(round(ta, 1)),
                        t_of_node.get(round(tb, 1)))
                if self.draw_dimension(
                        self.project(wa), self.project(wb), tb - ta, font,
                        span=span,
                        editable=(adj is not None and
                                  self.dim_edit_block(span, adj) is None),
                        # EJ / guide gaps are the point of placing a bellows:
                        # draw them even when short or crowded
                        force=(round(ta, 1) in ej_t and round(tb, 1) in ej_t)
                        ) is False:
                    skipped += 1          # only those a collision hid
            for el in group["els"]:
                pa = self.project(self.model.nodes[el.i].pos)
                pb = self.project(self.model.nodes[el.j].pos)
                seg = math.hypot(pb[0] - pa[0], pb[1] - pa[1])
                od = round(el.sec.od, 1)
                if seg > sizes.get(od, (0, None, None))[0]:
                    sizes[od] = (seg, ((pa[0] + pb[0]) / 2,
                                       (pa[1] + pb[1]) / 2),
                                 (-(pb[1] - pa[1]) / seg,
                                  (pb[0] - pa[0]) / seg))
        font = self.size_font
        mid_x, mid_y = self.cv.winfo_width() / 2, self.cv.winfo_height() / 2
        for od, (_seg, mid, nrm) in sizes.items():
            nps = nps_of(od)
            if nps is None:
                continue
            # keep the bore clear of the 3D tube: chip it beside the pipe
            if (mid[0] - mid_x) * nrm[0] + (mid[1] - mid_y) * nrm[1] < 0:
                nrm = (-nrm[0], -nrm[1])
            half = (od * self.scale * self.zoom / 2 if self.solid.get()
                    else 0.0)
            tx = mid[0] + nrm[0] * (half + 16)
            ty = mid[1] + nrm[1] * (half + 16)
            text = f'{nps:g}"'
            tw = font.measure(text) / 2 + 5
            th = font.metrics("linespace") / 2 + 1
            cv.create_rectangle(tx - tw, ty - th, tx + tw, ty + th,
                                fill=BG, outline="#3b4a63")
            cv.create_text(tx, ty, text=text, fill="#e8eef7", font=font)
        if skipped:
            cv.create_text(12, 12, anchor="nw", fill=MUTED,
                           text=f"겹쳐서 숨긴 치수 {skipped}개 "
                                f"(확대하면 표시)",
                           font=("Segoe UI", 8))

    def draw_dimension(self, pa, pb, length, font, span=None, editable=True,
                       force=False):
        """One measured span, offset clear of the pipe (double-click edits)."""
        cv = self.cv
        dx, dy = pb[0] - pa[0], pb[1] - pa[1]
        seg = math.hypot(dx, dy)
        text = f"{length:.0f}"
        width = font.measure(text)
        mx0, my0 = (pa[0] + pb[0]) / 2, (pa[1] + pb[1]) / 2
        if not (-20 <= mx0 <= cv.winfo_width() + 20
                and -20 <= my0 <= cv.winfo_height() + 20):
            return True              # off screen: not drawn, not "hidden"
        if seg < 6 or (seg < width + 10 and not force):
            return None              # too short to carry text: not "hidden"
        ux, uy = dx / seg, dy / seg
        nx, ny = -uy, ux
        mx, my = (pa[0] + pb[0]) / 2, (pa[1] + pb[1]) / 2
        if (mx - self.ox) * nx + (my - self.oy) * ny < 0:
            nx, ny = -nx, -ny
        # off the visible canvas: nothing to draw, and nothing hidden either
        if not (-20 <= mx <= cv.winfo_width() + 20
                and -20 <= my <= cv.winfo_height() + 20):
            return True
        # the text box must not land on a symbol, label or other dimension:
        # try the outer side, then the inner side, then a step further out
        ang = -math.atan2(uy, ux)
        if math.degrees(ang) > 90:
            ang -= math.pi
        elif math.degrees(ang) <= -90:
            ang += math.pi
        ca0, sa0 = math.cos(ang), math.sin(ang)
        hw0, hh0 = width / 2 + 4, font.metrics("linespace") / 2
        selected = span is not None and span == self.dim_sel_span
        chosen = fallback = None
        o1, o2 = 18 * DIM_EXT, 34 * DIM_EXT      # extension line lengths
        for sign, off in ((1, o1), (-1, o1), (1, o2), (-1, o2)):
            cx0 = mx + nx * sign * off
            cy0 = my + ny * sign * off
            xs, ys = [], []
            for sx, sy in ((-hw0, -hh0), (hw0, -hh0), (hw0, hh0),
                           (-hw0, hh0)):
                xs.append(cx0 + sx * ca0 + sy * sa0)
                ys.append(cy0 - sx * sa0 + sy * ca0)
            box = (min(xs), min(ys), max(xs), max(ys))
            if force and fallback is None:
                fallback = (sign, off, box)
            if selected or self._free(box):
                chosen = (sign, off, box)
                break
        if chosen is None:
            chosen = fallback        # forced: crowded is better than missing
        if chosen is None:
            return False
        sign, off, box = chosen
        nx, ny = nx * sign, ny * sign
        self._occupy(box)
        a = (pa[0] + nx * off, pa[1] + ny * off)
        b = (pb[0] + nx * off, pb[1] + ny * off)
        cv.create_line(*a, *b, fill=MUTED)
        over = 4 * DIM_EXT                       # past the dimension line
        for p, q in ((pa, a), (pb, b)):
            cv.create_line(p[0] + nx * 4, p[1] + ny * 4,
                           q[0] + nx * over, q[1] + ny * over, fill=MUTED)
            cv.create_line(q[0] - ux * 4 + nx * 3, q[1] - uy * 4 + ny * 3,
                           q[0] + ux * 4 - nx * 3, q[1] + uy * 4 - ny * 3,
                           fill=MUTED)
        angle = -math.degrees(math.atan2(uy, ux))
        if angle > 90:
            angle -= 180
        elif angle <= -90:
            angle += 180
        ca, sa = math.cos(math.radians(angle)), math.sin(math.radians(angle))
        cx, cy = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
        hw, hh = width / 2 + 4, font.metrics("linespace") / 2
        corners = []
        for sx, sy in ((-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)):
            corners += [cx + sx * ca + sy * sa, cy - sx * sa + sy * ca]
        cv.create_polygon(*corners, fill=BG, outline="")
        item = cv.create_text(cx, cy, text=text, angle=angle, font=font,
                              fill="#e6eef9" if editable else DIM_OFF_C,
                              tags=("dimtext",))
        if span is not None:
            self.dim_spans[item] = span
            if span == self.dim_sel_span:       # clicked: show it is selected
                bb = cv.bbox(item)
                if bb:
                    cv.create_rectangle(bb[0] - 4, bb[1] - 3,
                                        bb[2] + 4, bb[3] + 3,
                                        outline=SEL_C, dash=(2, 2))
        return True

    # -------------------------------------------------- dimension editing
    def hit_dimension(self, x, y):
        """The dimension span under the pointer, if any."""
        for item in reversed(self.cv.find_overlapping(x - 8, y - 8,
                                                      x + 8, y + 8)):
            if item in self.dim_spans:
                return self.dim_spans[item]
        return None

    def on_undo_key(self, _event=None):
        """Ctrl+Z: undo the last geometry / support / loop / EJ edit."""
        focus = self.root.focus_get()
        if isinstance(focus, (tk.Entry, tk.Text, tk.Spinbox, ttk.Entry)):
            return None                     # typing in a field: its own undo
        self.close_dim_editor()
        self.undo_geometry()
        return "break"

    def remember(self):
        """Snapshot for Ctrl+Z before a support edit."""
        if self.base:
            self.push_geometry()

    def on_key(self, event):
        """A clicked dimension takes typing: digits start the edit, Enter too."""
        focus = self.root.focus_get()
        if isinstance(focus, (tk.Entry, tk.Text, tk.Spinbox)):
            return
        if event.keysym in ("f", "F"):
            self.reset_view()
            return "break"
        if self.dim_sel_span is not None:
            if event.keysym == "Return":
                self.edit_selected_dimension()
                return "break"
            if event.char and (event.char.isdigit() or event.char == "."):
                self.edit_selected_dimension(initial=event.char)
                return "break"
        if event.keysym in ("Delete", "BackSpace"):
            if self.loop_sel is not None:
                self.delete_loop(self.loop_sel)
                return "break"
            if self.ej_sel is not None:
                self.delete_expansion()
                return "break"
            if self.selected_valve() is not None:
                self.delete_valve()
                return "break"

    def edit_selected_dimension(self, initial=None):
        span = self.dim_sel_span
        if span is None:
            return
        item = next((i for i, s in self.dim_spans.items() if s == span), None)
        if item is None:
            self.redraw()
            item = next((i for i, s in self.dim_spans.items()
                         if s == span), None)
        if item is None:
            return
        x, y = self.cv.coords(item)
        self.edit_dimension(item, x, y, initial=initial)

    def on_dim_double(self, event):
        """Double-click a pipe length on the drawing to edit that value."""
        if not self.dim_spans:
            return
        for item in reversed(self.cv.find_overlapping(
                event.x - 8, event.y - 8, event.x + 8, event.y + 8)):
            if item in self.dim_spans:
                self.edit_dimension(item, event.x, event.y)
                return "break"

    def edit_dimension(self, item, x, y, initial=None):
        """Inline entry sitting on the dimension text."""
        span = self.dim_spans.get(item)
        if span is None or not self.base:
            return
        reason = self.dim_edit_block(span)
        if reason:
            self.write_result(f"치수 수정 불가: {reason}")
            return
        self.close_dim_editor()
        length = math.dist(span[0], span[1])
        box = tk.Entry(self.cv, width=8, justify="center", bg="#131a27",
                       fg="#e8eef7", insertbackground="#e8eef7",
                       relief="flat", highlightthickness=1,
                       highlightbackground="#8fd694")
        box.insert(0, f"{length:.0f}" if initial is None else str(initial))
        if initial is None:
            box.select_range(0, "end")
        self.dim_box = box
        self.dim_entry = self.cv.create_window(x, y, window=box,
                                               tags=("dimedit",))
        box.focus_set()
        box.bind("<Return>", lambda e: self.commit_dimension(span))
        box.bind("<Escape>", lambda e: self.close_dim_editor())
        box.bind("<FocusOut>", lambda e: self.commit_dimension(span))

    def close_dim_editor(self):
        """Drop the refs first: destroying the entry must not re-commit."""
        box, win = self.dim_box, self.dim_entry
        self.dim_box = self.dim_entry = None
        if win is not None:
            try:
                self.cv.delete(win)
            except tk.TclError:
                pass
        if box is not None:
            try:
                box.destroy()
            except tk.TclError:
                pass

    def commit_dimension(self, span):
        box = self.dim_box
        if box is None:
            return
        try:
            text = box.get().strip()
        except tk.TclError:
            self.close_dim_editor()
            return
        self.close_dim_editor()
        try:
            new = float(text)
        except ValueError:
            return
        self.stretch_dimension(span, new)

    def base_adjacency(self):
        """Node -> neighbours over the editable (base) elements."""
        adj = {}
        for el in self.base.elements:
            adj.setdefault(el.i, []).append(el.j)
            adj.setdefault(el.j, []).append(el.i)
        return adj

    def element_containing(self, point):
        """Base element whose segment holds this point (a split station)."""
        for el in self.base.elements:
            a = self.base.nodes[el.i].pos
            b = self.base.nodes[el.j].pos
            ab = [b[k] - a[k] for k in range(3)]
            length2 = sum(c * c for c in ab)
            if length2 < 1e-9:
                continue
            ap = [point[k] - a[k] for k in range(3)]
            t = sum(ap[k] * ab[k] for k in range(3)) / length2
            if t < 0.0 or t > 1.0:
                continue
            foot = [a[k] + ab[k] * t for k in range(3)]
            if math.dist(foot, point) <= 0.5:
                return el
        return None

    def dim_move_set(self, span, adj=None):
        """Base nodes that this dimension slides, or None when impossible.

        A station may fall inside a leg: 분석 실행 splits the leg at every
        support, so the analysed model has a node that base does not.  The
        plane then comes from the dimension's own coordinates and the move
        starts from the base nodes beyond it, which maps the split station
        straight back onto the original leg.
        """
        wa, wb, u, na, nb = span
        if not self.base or not self.base.nodes or not self.base.elements:
            return None
        nodes = self.base.nodes
        proj = lambda p: sum(p[k] * u[k] for k in range(3))
        tb = proj(wb)
        if (nb is not None and nb < len(nodes)
                and math.dist(nodes[nb].pos, wb) <= 2.0):
            seeds = [nb]
        else:
            # support/member station inside a leg: map it back to that leg
            host = self.element_containing(wb)
            if host is None:
                return None
            seeds = [n for n in (host.i, host.j)
                     if proj(nodes[n].pos) > tb + 1e-6][:1]
            if not seeds:
                return None
        if adj is None:
            adj = self.base_adjacency()
        before = lambda p: proj(p) < tb - 1e-6
        keep, stack = set(), list(seeds)
        while stack:
            cur = stack.pop()
            if cur in keep:
                continue
            keep.add(cur)
            for other in adj.get(cur, ()):
                # the dimension plane is the cut: never walk back across it
                if before(nodes[cur].pos) != before(nodes[other].pos):
                    continue
                stack.append(other)
        if na is not None and na < len(nodes) and na in keep:
            return None             # the fixed end would be dragged along
        return keep

    def dim_edit_block(self, span, adj=None):
        """Why a dimension cannot be edited, or None when it can."""
        if math.dist(span[0], span[1]) < 1e-6:
            return "길이가 0인 치수는 바꿀 수 없습니다."
        if self.loop_dimension(span) is not None:
            return None                       # a loop leg: rebuilt symmetric
        if self.dim_move_set(span, adj) is None:
            return ("이 치수 너머에 이동할 배관이 없습니다 "
                    "(끝단을 벗어난 지지점·부재).")
        return None

    def shift_past_plane(self, u, tb, delta):
        """Supports, members and loop marks sitting on/after the plane move
        with the geometry (split stations are not node coordinates)."""
        def beyond(p):
            # 1 mm tolerance: a split station is stored a hair either side
            return sum(p[k] * u[k] for k in range(3)) >= tb - 1.0
        for s in self.supports:
            if beyond(s["at"]):
                s["at"] = [s["at"][k] + delta[k] for k in range(3)]
        for i, m in enumerate(self.members):
            if beyond(m):
                self.members[i] = [m[k] + delta[k] for k in range(3)]
        for rec in self.loops:
            if beyond(rec["at"]):
                rec["at"] = [rec["at"][k] + delta[k] for k in range(3)]

    LOOP_LEGS = {"U": ("h", "w", "h"),
                 "U6": ("lift", "h", "w", "h", "lift")}

    def loop_dimension(self, span):
        """(loop index, 'h' | 'w' | 'lift', full leg length) when this
        dimension lies on a loop leg, else None. A leg cut by its shoes
        still counts: the edit then changes the leg by the same amount."""
        if not self.base or not span:
            return None
        wa, wb = span[0], span[1]
        nodes = self.base.nodes
        for index, rec in enumerate(self.loops):
            legs = self.LOOP_LEGS.get(rec.get("type"))
            corners = rec.get("corners") or []
            if not legs or len(corners) != len(legs) + 1:
                continue
            if any(n >= len(nodes) for n in corners):
                continue
            pos = [nodes[n].pos for n in corners]
            for k, field in enumerate(legs):
                p, q = pos[k], pos[k + 1]
                if seg_gap(wa, p, q) < 1.0 and seg_gap(wb, p, q) < 1.0:
                    return index, field, math.dist(p, q)
        return None

    def resize_loop_leg(self, found, old_span, new_span):
        """Both legs of a pair follow: the loop is rebuilt symmetric."""
        index, field, full = found
        rec = self.loops[index]
        value = full + (new_span - old_span)
        if value < 2 * LOOP_BEND_R * rec["od"] + 50.0:
            self.write_result(f"루프 치수 수정 불가: {value:.0f} mm는 "
                              "엘보 2개(1.5D)가 들어갈 길이보다 짧습니다.")
            return
        self.loop_sel = index
        self.sync_loop_panel(rec)
        var = {"h": self.v_loop_h, "w": self.v_loop_w,
               "lift": self.v_loop_lift}[field]
        var.set(f"{value:.0f}")
        self.apply_loop_changes(manual=True)
        name = {"h": "높이 H(양쪽 레그)", "w": "폭 W",
                "lift": "상승(양쪽 수직 레그)"}[field]
        self.write_result(f"루프 L{index + 1} {name} {full:.0f} → "
                          f"{value:.0f} mm — 대칭으로 다시 만들었습니다. "
                          "[해석 실행]을 눌러 다시 계산하세요.")

    def stretch_dimension(self, span, new):
        """Set a pipe length by sliding the far side of the dimension plane;
        loops and branches on that side move rigidly. A loop leg instead
        rebuilds the loop, so the opposite leg changes with it."""
        found = self.loop_dimension(span)
        if found is not None:
            old = math.dist(span[0], span[1])
            if new >= 10.0 and abs(new - old) >= 0.5:
                self.resize_loop_leg(found, old, new)
            return
        reason = self.dim_edit_block(span)
        if reason:
            self.write_result(f"치수 수정 불가: {reason}")
            return
        wa, wb, u, _na, _nb = span
        old = math.dist(wa, wb)
        if old < 1e-6 or new < 10.0 or abs(new - old) < 0.5:
            return
        keep = self.dim_move_set(span)
        if not keep:
            self.write_result("치수 수정 불가: 이 치수 너머에 이동할 배관이 "
                              "없습니다.")
            return
        nodes = self.base.nodes
        tb = sum(wb[k] * u[k] for k in range(3))
        self.push_geometry()
        delta = [u[k] * (new - old) for k in range(3)]
        moved = {nid: tuple(nodes[nid].pos) for nid in keep}
        for nid, pos in moved.items():
            nodes[nid].pos = tuple(pos[k] + delta[k] for k in range(3))
        self.shift_past_plane(u, tb, delta)
        self.after_edit(f"배관길이 수정: {old:.0f} → {new:.0f} mm")

    def displacement_vectors(self):
        """{node id: [dx, dy, dz]} operating movement (sustained + thermal)."""
        moves = {d["node"]: d for d in self.report["node_displacements"]}
        raw = {}
        for node in self.model.nodes:
            d = moves.get(node.name)
            if d:
                raw[node.id] = [d["sustained_mm"][k] + d["thermal_mm"][k]
                                for k in range(3)]
        return raw

    def draw_displacement(self):
        """Dashed deformed centreline (yellow), exaggerated to be visible."""
        raw = self.displacement_vectors()
        biggest = max((math.dist((0, 0, 0), v) for v in raw.values()),
                      default=0.0)
        self.disp_vec = raw
        if biggest <= 1e-9:
            return
        factor = (55.0 / self.scale / self.zoom) / biggest
        moved = {nid: [self.model.nodes[nid].pos[k] + vec[k] * factor
                       for k in range(3)] for nid, vec in raw.items()}
        for el in self.model.elements:
            if el.i in moved and el.j in moved:
                a, b = self.project(moved[el.i]), self.project(moved[el.j])
                self.cv.create_line(*a, *b, fill=DISP_C, dash=(5, 4), width=2)
        self.disp_factor = factor

    def place_block(self, x, y, lines, colour, candidates, force=False):
        """A boxed multi-line label at the first free candidate offset, with a
        leader from (x, y). Returns its box or None when nothing fitted."""
        cv = self.cv
        fonts = [self.disp_font] + [self.disp_small] * (len(lines) - 1)
        w = max(f.measure(t) for f, t in zip(fonts, lines)) + 8
        h = sum(f.metrics("linespace") for f in fonts) + 4
        cw, ch = cv.winfo_width(), cv.winfo_height()
        for dx, dy in candidates:
            x0 = x + dx if dx >= 0 else x + dx - w
            y0 = y + dy if dy >= 0 else y + dy - h
            box = (x0, y0, x0 + w, y0 + h)
            inside = box[0] >= 0 and box[1] >= 0 and box[2] <= cw \
                and box[3] <= ch
            if force or (inside and self._free(box)):
                # leader from the point to the nearest corner of the box
                cx = box[0] if dx >= 0 else box[2]
                cy = box[1] if dy >= 0 else box[3]
                cv.create_line(x, y, cx, cy, fill=colour)
                cv.create_rectangle(*box, fill=BG, outline=colour)
                ty = box[1] + 2
                for f, t in zip(fonts, lines):
                    cv.create_text(box[0] + 4, ty, anchor="nw", text=t,
                                   fill=colour, font=f)
                    ty += f.metrics("linespace")
                self._occupy(box)
                return box
        return None

    def elbow_points(self):
        """(corners, welds, weld_corner) of the elbows in the model.

        A PCF bend is two elements: weld end -> axis intersection -> weld end.
        The intersection (corner) is the node where two elbow elements meet at
        an angle; every other elbow node is a weld end (back-to-back elbows
        meet in a straight line, so their shared weld is not a corner).
        weld_corner maps a weld end to the corners it runs straight into."""
        nodes = self.model.nodes
        touching = {}
        for el in self.model.elements:
            if el.kind == "elbow":
                touching.setdefault(el.i, []).append(el)
                touching.setdefault(el.j, []).append(el)

        def direction(el, start):
            a = nodes[start].pos
            b = nodes[el.j if start == el.i else el.i].pos
            d = math.dist(a, b) or 1.0
            return [(b[k] - a[k]) / d for k in range(3)]

        corners = set()
        for nid, els in touching.items():
            dirs = [direction(el, nid) for el in els]
            if any(sum(p[k] * q[k] for k in range(3)) > -0.999
                   for n, p in enumerate(dirs) for q in dirs[n + 1:]):
                corners.add(nid)
        welds = set(touching) - corners
        weld_corner = {}
        for el in self.model.elements:
            if el.kind != "elbow":
                continue
            for w, c in ((el.i, el.j), (el.j, el.i)):
                if w in welds and c in corners:
                    weld_corner.setdefault(w, []).append(c)
        return corners, welds, weld_corner

    def draw_displacement_labels(self, limit=8):
        """Where the pipe moves and by how much: at the largest movements on
        screen a dot, a direction arrow, and a box with the total (mm) and
        its X / Y / Z parts. Shown in every view mode, never overprinting."""
        raw = getattr(self, "disp_vec", None) or self.displacement_vectors()
        self.disp_vec = raw
        if not raw:
            return
        cv = self.cv
        cw, ch = cv.winfo_width(), cv.winfo_height()
        mags = {nid: math.dist((0, 0, 0), v) for nid, v in raw.items()}
        peak = max(mags.values(), default=0.0)
        if peak < 0.05:
            return
        # one value per elbow: at its axis corner, or at its weld ends
        corners, welds, _ = self.elbow_points()
        hidden = welds if self.disp_point.get() == "corner" else corners
        shown = 0
        for nid in sorted(mags, key=lambda n: -mags[n]):
            if shown >= limit or mags[nid] < max(peak * 0.05, 0.3):
                break
            if nid in hidden:
                continue
            node = self.model.nodes[nid]
            px, py = self.project(node.pos)
            if not (0 <= px <= cw and 0 <= py <= ch):
                continue
            vec = raw[nid]
            # direction: the projected movement, drawn a fixed 24 px long
            q = self.project([node.pos[k] + vec[k] for k in range(3)])
            dx, dy = q[0] - px, q[1] - py
            n = math.hypot(dx, dy)
            parts = "  ".join(f"{axis}{vec[k]:+.1f}"
                              for k, axis in enumerate("XYZ"))
            head = f"{disp_text(mags[nid])} mm" + (" 최대" if mags[nid] >= peak
                                                    else "")
            box = self.place_block(px, py, [head, parts], DISP_C,
                                   ((16, -30), (16, 12), (-16, -30),
                                    (-16, 12), (30, -8), (-30, -8)))
            if box is None:
                continue
            shown += 1
            cv.create_oval(px - 3, py - 3, px + 3, py + 3, fill=DISP_C,
                           outline="")
            if self.show_vectors.get() and n > 1e-6:
                ux, uy = dx / n, dy / n
                cv.create_line(px, py, px + ux * 24, py + uy * 24,
                               fill=PASS_C, width=2, arrow="last",
                               arrowshape=(8, 10, 4))

    def draw_axial_extension(self, raw):
        """How much each long leg grew or shrank along its own axis."""
        if not self.model:
            return
        shown = 0
        nodes = self.model.nodes
        # one ΔL per straight leg (supports do not split it). Its two
        # measuring points: the elbow axis corners at the leg ends ("엘보축"),
        # or the elbow weld ends just inside them ("용접점")
        corners, _welds, _ = self.elbow_points()
        to_corner = self.disp_point.get() == "corner"
        for group in self.dimension_groups():
            el = group["els"][0]
            u = list(group["key"])
            origin = nodes[el.i].pos
            ordered = sorted(group["nodes"],
                             key=lambda n: sum((nodes[n].pos[k] - origin[k])
                                               * u[k] for k in range(3)))
            if len(ordered) < 2:
                continue
            ni, nj = ordered[0], ordered[-1]
            if not to_corner:
                if ni in corners and len(ordered) > 2:
                    ni = ordered[1]
                if nj in corners and len(ordered) > 2:
                    nj = ordered[-2]
            if ni not in raw or nj not in raw:
                continue
            a, b = nodes[ni].pos, nodes[nj].pos
            length = math.dist(a, b)
            if length < 500.0:
                continue
            el = max(group["els"], key=lambda e: e.sec.od)
            dl = sum((raw[nj][k] - raw[ni][k]) * u[k] for k in range(3))
            if abs(dl) < 0.1:
                continue
            # off the tube, clear of the 3D pipe's real width, on a dark box;
            # tried at 1/3 and 2/3 of the leg on both sides, wherever free
            pa, pb = self.project(a), self.project(b)
            dx, dy = pb[0] - pa[0], pb[1] - pa[1]
            mx, my = (pa[0] + pb[0]) / 2, (pa[1] + pb[1]) / 2
            if not (0 <= mx <= self.cv.winfo_width()
                    and 0 <= my <= self.cv.winfo_height()):
                continue            # off screen: the label budget is for view
            seg = math.hypot(dx, dy) or 1.0
            nx, ny = -dy / seg, dx / seg
            half = (el.sec.od * self.scale * self.zoom / 2.0
                    if self.solid.get() else 1.0)
            text = f"ΔL {dl:+.1f}"
            font = self.delta_font
            tw = font.measure(text)
            th = font.metrics("linespace")
            gap = half + 6 + abs(nx) * tw / 2 + abs(ny) * th / 2
            placed = False
            for frac in (1 / 3.0, 2 / 3.0, 0.5):
                px, py = pa[0] + dx * frac, pa[1] + dy * frac
                for side in (1, -1):
                    cx, cy = px + nx * gap * side, py + ny * gap * side
                    box = (cx - tw / 2 - 3, cy - th / 2,
                           cx + tw / 2 + 3, cy + th / 2)
                    inside = (box[0] >= 0 and box[1] >= 0
                              and box[2] <= self.cv.winfo_width()
                              and box[3] <= self.cv.winfo_height())
                    if inside and self._free(box):
                        # the two points ΔL is measured between: an amber
                        # tick across the pipe at each, and a leader from the
                        # label to the leg it belongs to
                        tick = half + 7
                        for q in (pa, pb):
                            self.cv.create_line(q[0] - nx * tick,
                                                q[1] - ny * tick,
                                                q[0] + nx * tick,
                                                q[1] + ny * tick,
                                                fill=DELTA_C, width=2)
                        ex = cx - nx * side * (abs(nx) * tw / 2
                                               + abs(ny) * th / 2)
                        ey = cy - ny * side * (abs(nx) * tw / 2
                                               + abs(ny) * th / 2)
                        self.cv.create_line(px, py, ex, ey, fill=DELTA_C,
                                            dash=(3, 2))
                        self.cv.create_oval(px - 2, py - 2, px + 2, py + 2,
                                            fill=DELTA_C, outline="")
                        self.cv.create_rectangle(*box, fill=BG,
                                                 outline="#6b4a1e")
                        self.cv.create_text(cx, cy, fill=DELTA_C, text=text,
                                            font=font)
                        self._occupy(box)
                        placed = True
                        break
                if placed:
                    break
            if not placed:
                continue
            shown += 1
            if shown >= 12:
                break

    # ------------------------------------------------ uncluttered placement
    # Every text item is a fixed pixel size (it never scales with zoom), and is
    # only drawn where it overlaps nothing already placed: symbols first, then
    # support labels, then dimensions. What does not fit is counted, not drawn.
    def _free(self, box):
        x0, y0, x1, y1 = box
        return not any(x0 < b[2] and b[0] < x1 and y0 < b[3] and b[1] < y1
                       for b in self._occupied)

    def _occupy(self, box):
        self._occupied.append(box)

    def place_text(self, x, y, text, font, fill, candidates, force=False,
                   backdrop=False):
        """Draw `text` at the first candidate (dx, dy, anchor) that collides
        with nothing; returns True when it was drawn."""
        w = font.measure(text)
        h = font.metrics("linespace")
        for dx, dy, anchor in candidates:
            cx, cy = x + dx, y + dy
            x0 = (cx - w / 2 if anchor in ("n", "s", "center")
                  else cx - w if anchor.endswith("e") or anchor == "e" else cx)
            y0 = (cy - h / 2 if anchor in ("w", "e", "center")
                  else cy - h if anchor.startswith("s") else cy)
            box = (x0 - 2, y0 - 1, x0 + w + 2, y0 + h + 1)
            inside = (box[0] >= 0 and box[1] >= 0
                      and box[2] <= self.cv.winfo_width()
                      and box[3] <= self.cv.winfo_height())
            if force or (inside and self._free(box)):
                if backdrop:
                    self.cv.create_rectangle(*box, fill=BG, outline="")
                self.cv.create_text(cx, cy, anchor=anchor, text=text,
                                    fill=fill, font=font)
                self._occupy(box)
                return True
        return False

    # ---------------------------------------------------------------- verdict
    CHECK_NAMES = (("sustained_stress", "SUS"), ("expansion_stress", "EXP"),
                   ("occasional_stress", "OCC"), ("hoop_stress", "HOOP"))

    def failures(self):
        """[(ratio, check, node name)] for every element end above 100 %,
        the worst check per node, worst first."""
        worst = {}
        for e in self.report.get("elements", []):
            sh = e.get("Sh_mpa") or 0.0
            occ = max((e.get("occasional_mpa") or {}).values(), default=0.0)
            hoop = e.get("hoop_mpa", 0.0) / sh if sh else 0.0
            for end in e["ends"]:
                checks = [(end.get("SL_ratio", 0.0), "SUS"),
                          (end.get("SE_ratio", 0.0), "EXP"),
                          (occ / (1.33 * sh) if sh else 0.0, "OCC"),
                          (hoop, "HOOP")]
                ratio, name = max(checks)
                if ratio > 1.0 and ratio > worst.get(end["node"], (0, ""))[0]:
                    worst[end["node"]] = (ratio, name)
        return sorted(((r, c, n) for n, (r, c) in worst.items()),
                      reverse=True)

    def draw_verdict(self):
        """PASS / FAIL banner, and a red ring on every failing location."""
        cv = self.cv
        sr = self.report["stress_results"]
        ok = sr.get("code_compliance") == "pass"
        colour = PASS_C if ok else "#ff4d4d"
        lines = []
        for key, short in self.CHECK_NAMES:
            v = sr.get(key) or {}
            ratio = v.get("ratio", 0.0)
            if (not ok and ratio > 1.0) or (ok and key == "expansion_stress"):
                lines.append(f"{short} {ratio * 100:.1f}% @ {v.get('location')}")
        if ok:
            worst = max(((sr.get(k) or {}).get("ratio", 0.0), s)
                        for k, s in self.CHECK_NAMES)
            lines = [f"최대 {worst[1]} {worst[0] * 100:.1f}%"]
        title = "PASS" if ok else "FAIL"
        big = ("Segoe UI", 18, "bold")
        # the lines under the verdict are read at a glance too: nearly as big
        small = tkfont.Font(family="Segoe UI", size=14, weight="bold")
        fbig = tkfont.Font(family="Segoe UI", size=18, weight="bold")
        w = max([fbig.measure(title)] + [small.measure(t) for t in lines]) + 24
        h = fbig.metrics("linespace") + len(lines) * \
            small.metrics("linespace") + 12
        cw = cv.winfo_width()
        x0 = cw / 2 - w / 2
        for y0 in (8, 46, 90):
            box = (x0, y0, x0 + w, y0 + h)
            if self._free(box):
                break
        cv.create_rectangle(*box, fill="#0f1522", outline=colour, width=3)
        cv.create_text(cw / 2, box[1] + 6, anchor="n", text=title,
                       fill=colour, font=big)
        ty = box[1] + 6 + fbig.metrics("linespace")
        for t in lines:
            cv.create_text(cw / 2, ty, anchor="n", text=t, fill=colour,
                           font=small)
            ty += small.metrics("linespace")
        self._occupy(box)
        if ok:
            return
        # every failing location: a red ring and, where it fits, its ratio
        pos = {n.name: n.pos for n in self.model.nodes}
        for ratio, check, name in self.failures()[:40]:
            if name not in pos:
                continue
            px, py = self.project(pos[name])
            cv.create_oval(px - 12, py - 12, px + 12, py + 12,
                           outline="#ff4d4d", width=3)
            cv.create_oval(px - 17, py - 17, px + 17, py + 17,
                           outline="#ff4d4d", width=1, dash=(3, 3))
            self.place_text(px, py, f"FAIL {check} {ratio * 100:.0f}%",
                            self.label_bold, "#ff6b6b",
                            ((0, -20, "s"), (0, 20, "n"), (20, 0, "w"),
                             (-20, 0, "e")))

    def support_groups(self):
        """Supports sharing one point (a shoe and its guide): [[index, ...]]."""
        groups = []
        for i, s in enumerate(self.supports):
            for g in groups:
                if math.dist(self.supports[g[0]]["at"], s["at"]) < 5.0:
                    g.append(i)
                    break
            else:
                groups.append([i])
        return groups

    def draw_supports(self):
        """Symbols, then one label per support point where it fits.

        Where support points crowd together on screen (a long line seen
        whole) the 3D symbol shrinks to a small marker; zooming in brings the
        full symbol back. Text stays the same pixel size at any zoom.
        """
        groups = self.support_groups()
        pts = [self.project(self.supports[g[0]]["at"]) for g in groups]
        compact = []
        for gi, p in enumerate(pts):
            near = min((math.hypot(p[0] - q[0], p[1] - q[1])
                        for gj, q in enumerate(pts) if gj != gi),
                       default=1e9)
            selected = self.sel is not None and self.sel in groups[gi]
            compact.append(near < CROWDED_PX and not selected)
        boxes = []
        for gi, g in enumerate(groups):
            x, y = pts[gi]
            first = self.cv.create_line(x, y, x, y)     # id marker, invisible
            for i in g:
                self.draw_support(i, self.supports[i], compact[gi])
            # occupy what the symbol really covers, not a generous square
            last = self.cv.find_all()[-1]
            box = self.cv.bbox(*range(first, last + 1)) or (x, y, x, y)
            box = (box[0] - 1, box[1] - 1, box[2] + 1, box[3] + 1)
            self._occupy(box)
            boxes.append(box)
        if not self.show_sup_text.get():
            return
        # labels: the selected point first, so it is never the one dropped,
        # then anchors, then the rest along the line
        def rank(gi):
            if self.sel in groups[gi]:
                return 0
            if any(self.supports[i]["type"] == "ANCHOR" for i in groups[gi]):
                return 1
            return 2
        order = sorted(range(len(groups)), key=rank)
        cw, ch = self.cv.winfo_width(), self.cv.winfo_height()
        for gi in order:
            g = groups[gi]
            x, y = pts[gi]
            if not (-20 <= x <= cw + 20 and -20 <= y <= ch + 20):
                continue                 # off screen: not drawn, not "hidden"
            selected = self.sel in g
            names = []
            for i in g:
                name = TYPE_LABEL.get(self.supports[i]["type"],
                                      self.supports[i]["type"])
                names.append(name.replace(" (", " ").replace("축)", ""))
            text = "·".join(f"S{i + 1}" for i in g) + " " + "/".join(
                dict.fromkeys(names))
            kind = mdl.SUPPORT_KIND.get(self.supports[g[0]]["type"], "Z")
            color = kind_color(kind)
            # just outside the symbol's own box: below, above, right, left
            b = boxes[gi]
            down, up = b[3] + 2 - y, y - b[1] + 2
            right, left = b[2] + 3 - x, x - b[0] + 3
            if not self.place_text(
                    x, y, text, self.label_font, color,
                    ((0, down, "n"), (0, -up, "s"), (right, 0, "w"),
                     (-left, 0, "e")), force=selected):
                self._labels_skipped += 1
                continue
            if not compact[gi]:
                axes = " ".join(dict.fromkeys(
                    dir_text(mdl.SUPPORT_KIND.get(self.supports[i]["type"],
                                                  "Z")) for i in g))
                self.place_text(x, y, axes, self.label_font, MUTED,
                                ((right, 4, "w"), (-left, 4, "e")))
                for i in g:
                    s = self.supports[i]
                    if mdl.has_spring_type(s["type"]):
                        self.place_text(x, y, f"k={fmt(s.get('k'), 0.0)}",
                                        self.label_font, MUTED,
                                        ((right, 18, "w"), (-left, 18, "e")))

    def draw_support_marks(self):
        """Red X on the pipe at every support's exact point."""
        cv, r = self.cv, 4.5
        for i, s in enumerate(self.supports):
            if i == self.sel:
                continue
            x, y = self.project(s["at"])
            cv.create_line(x - r, y - r, x + r, y + r, fill=SUP_X_C, width=2)
            cv.create_line(x - r, y + r, x + r, y - r, fill=SUP_X_C, width=2)
        if self.sel is not None and self.sel < len(self.supports):
            # the selected support: a bright ring and a larger X on top
            x, y = self.project(self.supports[self.sel]["at"])
            for rad, w in ((20, 3), (13, 2)):
                cv.create_oval(x - rad, y - rad, x + rad, y + rad,
                               outline=SUP_SEL_C, width=w)
            R = 7
            cv.create_line(x - R, y - R, x + R, y + R, fill=SUP_SEL_C, width=3)
            cv.create_line(x - R, y + R, x + R, y - R, fill=SUP_SEL_C, width=3)
            cv.create_text(x + 24, y - 22, anchor="w",
                           text=f"S{self.sel + 1}", fill=SUP_SEL_C,
                           font=("Segoe UI", 11, "bold"))

    def draw_support(self, index, s, compact=False):
        p = self.project(s["at"])
        kind = mdl.SUPPORT_KIND.get(s["type"], "Z")
        color = kind_color(kind)
        if compact:
            # crowded view: a small marker in the support colour
            r = 5 if s["type"] == "ANCHOR" else 3.5
            if s["type"] == "ANCHOR":
                self.cv.create_rectangle(p[0] - r, p[1] - r, p[0] + r,
                                         p[1] + r, fill=color, outline="")
            elif kind in ("LATERAL", "X", "Y", "AXIAL"):
                self.cv.create_polygon(p[0], p[1] - r - 1, p[0] + r + 1, p[1],
                                       p[0], p[1] + r + 1, p[0] - r - 1, p[1],
                                       fill="", outline=color, width=2)
            else:
                self.cv.create_oval(p[0] - r, p[1] - r, p[0] + r, p[1] + r,
                                    fill=color, outline="")
        else:
            self.support_symbol(p[0], p[1], s["type"], color, at=s["at"])
        if index == self.sel:
            self.cv.create_oval(p[0] - 20, p[1] - 22, p[0] + 20, p[1] + 16,
                                outline=SEL_C, dash=(3, 2))

    def support_text(self, p, s, kind, color, number=None):
        """S-number and type under the symbol, restraint axis beside it."""
        cv, x, y = self.cv, p[0], p[1]
        name = TYPE_LABEL.get(s["type"], s["type"])
        name = name.replace(" (", " ").replace("축)", "")
        tag = f"S{number} " if number else ""
        cv.create_text(x, y + 30, anchor="n", fill=color, text=tag + name,
                       font=self.label_font)
        cv.create_text(x + 16, y + 4, anchor="w", fill=MUTED,
                       text=dir_text(kind), font=self.label_font)
        if mdl.has_spring_type(s["type"]):
            cv.create_text(x + 16, y + 16, anchor="w", fill=MUTED,
                           text=f"k={fmt(s.get('k'), 0.0)}",
                           font=self.label_font)

    def support_pipe(self, at):
        """Direction and outside diameter of the leg closest to `at`."""
        u, od = [1.0, 0.0, 0.0], 114.3
        best = None
        for el in (self.model.elements if self.model else ()):
            a = self.model.nodes[el.i].pos
            b = self.model.nodes[el.j].pos
            length = math.dist(a, b)
            if length < 1e-6:
                continue
            d = [(b[k] - a[k]) / length for k in range(3)]
            t = sum((at[k] - a[k]) * d[k] for k in range(3))
            t = max(0.0, min(length, t))
            foot = [a[k] + d[k] * t for k in range(3)]
            gap = math.dist(foot, at)
            if best is None or gap < best[0]:
                best = (gap, d, el.sec.od)
        if best is not None:
            u, od = best[1], best[2]
        return u, od

    def support_axes(self, at, lateral=False):
        """Screen unit vectors along the pipe and across it (isometric axes)."""
        u, _od = self.support_pipe(at)
        if lateral or abs(u[2]) > 0.7:
            lat = [u[1], -u[0], 0.0]
            size = math.hypot(lat[0], lat[1])
            u = ([lat[0] / size, lat[1] / size, 0.0] if size > 1e-6
                 else [1.0, 0.0, 0.0])
        w = [u[1], -u[0], 0.0]
        size = math.hypot(w[0], w[1])
        w = ([w[0] / size, w[1] / size, 0.0] if size > 1e-6
             else [1.0, 0.0, 0.0])
        base = self.project(at)

        def unit(v):
            q = self.project([at[k] + v[k] for k in range(3)])
            dx, dy = q[0] - base[0], q[1] - base[1]
            n = math.hypot(dx, dy)
            if n < 1e-6:
                return (1.0, 0.0)
            return (dx / n, dy / n)
        return unit(u), unit(w)

    def support_symbol(self, x, y, code, color, at=None, canvas=None,
                       axes=None):
        """Stress-isometric legend symbol: arrows that push on the pipe in
        each restrained direction (rest from below, hanger from above, guide
        from both sides, stopper along the pipe), springs as zig-zags and
        snubbers / sway braces as boxes. Fixed pixel size at any zoom.
        canvas/axes draw it elsewhere (the type preview) on given axes."""
        cv = canvas or self.cv
        if axes is not None:
            e1, e2 = axes
        elif at is not None:
            e1, e2 = self.support_axes(at, False)
        else:
            e1, e2 = (1.0, 0.0), (0.0, 1.0)
        up, down = (0.0, -1.0), (0.0, 1.0)
        r = 3.0
        if at is not None and self.solid.get():
            r = max(self.support_pipe(at)[1] * self.scale * self.zoom / 2, 3.0)
        off = r + 2.0
        L = 24.0
        ah = (9, 11, 4)                     # arrowhead: legend proportions

        def neg(v):
            return (-v[0], -v[1])

        def pt(v, dist):
            return (x + v[0] * dist, y + v[1] * dist)

        def arrow(d, length=L):
            """Arrow from outside (direction d from the pipe) onto the pipe."""
            tail, head = pt(d, off + length), pt(d, off)
            cv.create_line(*tail, *head, fill=color, width=2, arrow="last",
                           arrowshape=ah)
            return tail

        def tick(at_pt, v, half=6.0):
            cv.create_line(at_pt[0] - v[0] * half, at_pt[1] - v[1] * half,
                           at_pt[0] + v[0] * half, at_pt[1] + v[1] * half,
                           fill=color, width=2)

        def zigzag(d, start, stop, folds=6, amp=4.0):
            """Spring between distances start..stop along d (from the pipe)."""
            n = (-d[1], d[0])
            pts = [pt(d, start)]
            for i in range(1, folds):
                s = start + (stop - start) * i / folds
                side = amp if i % 2 else -amp
                p = pt(d, s)
                pts.append((p[0] + n[0] * side, p[1] + n[1] * side))
            pts.append(pt(d, stop))
            cv.create_line(*[c for p in pts for c in p], fill=color, width=2)

        def global_dir(k):
            if at is None:
                return ((1.0, 0.0), (0.6, 0.35), (0.0, -1.0))[k]
            base = self.project(at)
            q = list(at)
            q[k] += 1000.0
            p = self.project(q)
            dx, dy = p[0] - base[0], p[1] - base[1]
            n = math.hypot(dx, dy) or 1.0
            return (dx / n, dy / n)

        def box(d, label=None, hatch=False):
            """A box on a short link from the pipe (snubber, sway brace)."""
            c = pt(d, off + 28)
            cv.create_line(*pt(d, off), *pt(d, off + 18), fill=color, width=2)
            w, h = 14, 9
            cv.create_rectangle(c[0] - w, c[1] - h, c[0] + w, c[1] + h,
                                outline=color, width=2)
            if hatch:
                for i in (-6, 0, 6):
                    cv.create_line(c[0] + i - 4, c[1] + h - 1,
                                   c[0] + i + 4, c[1] - h + 1, fill=color)
            if label:
                cv.create_text(*c, text=label, fill=color,
                               font=("Segoe UI", 7, "bold"))

        resting = ("SHOE", "RESTING", "BASE-SUPPORT", "DUMMY-LEG", "TRUNNION",
                   "TRUNNION-SHOE", "RISER-CLAMP")
        guides = ("GUIDE", "ONLY-GUIDE", "BASE-GUIDE", "RISER-GUIDE",
                  "TRUNNION-GUIDE")
        if code in resting:
            tick(arrow(down), e1)
        elif code in ("HANGER", "RIGID-HANGER"):
            tick(arrow(up), e1)
        elif code == "U-BOLT":
            arrow(down)
            arrow(up)
        elif code == "SPRING-SUPPORT":
            zigzag(down, off + 8, off + 24, folds=7, amp=5.0)
            cv.create_line(*pt(down, off + 8), *pt(down, off), fill=color,
                           width=2, arrow="last", arrowshape=ah)
            cv.create_line(*pt(down, off + 24), *pt(down, off + 31),
                           fill=color, width=2)
            tick(pt(down, off + 31), e1, 7)
        elif code in ("SPRING-HANGER", "VARIABLE-SPRING", "CONSTANT-SPRING"):
            cv.create_line(*pt(up, off + 8), *pt(up, off), fill=color,
                           width=2, arrow="last", arrowshape=ah)
            zigzag(up, off + 8, off + 26, folds=7, amp=5.0)
            top = pt(up, off + 33)
            cv.create_line(*pt(up, off + 26), *top, fill=color, width=2)
            tick(top, (1.0, 0.0), 8)
            mid = pt(up, off + 17)
            if code == "CONSTANT-SPRING":
                # the constant-effort cam frame: a C around the spring
                cv.create_line(mid[0] + 9, mid[1] - 11, mid[0] - 9,
                               mid[1] - 11, mid[0] - 9, mid[1] + 11,
                               mid[0] + 9, mid[1] + 11, fill=color, width=2)
            tag = "C" if code == "CONSTANT-SPRING" else "V"
            cv.create_text(mid[0] + 14, mid[1], text=tag, anchor="w",
                           fill=color, font=("Segoe UI", 8, "bold"))
        elif code in guides:
            arrow(e2)
            arrow(neg(e2))
        elif code == "GUIDE-REST":
            arrow(e2)
            arrow(neg(e2))
            tick(arrow(down), e1)
        elif code in ("GUIDE-X", "GUIDE-Y"):
            g = global_dir(0 if code == "GUIDE-X" else 1)
            arrow(g)
            arrow(neg(g))
        elif code == "AXSTOP":
            arrow(e1)
            arrow(neg(e1))
        elif code == "DIR-STOPPER":
            arrow(e1)
            arrow(neg(e1))
            tick(arrow(down), e2)
        elif code == "ONE-DIR-STOPPER":
            # stops movement towards the -axis: it pushes the pipe +axis
            u3, _od = self.support_pipe(at) if at is not None else ([1, 0, 0],
                                                                    0)
            k = max(range(3), key=lambda i: abs(u3[i]))
            g = global_dir(k)
            arrow(neg(g))
            tick(arrow(down), e2)
        elif code == "3-WAY":
            for d in (e1, neg(e1), e2, neg(e2), up, down):
                arrow(d, 15)
            for dx, dy in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
                cv.create_line(x + dx * (off + 2), y + dy * (off + 2),
                               x + dx * (off + 7), y + dy * (off + 7),
                               fill=color, width=1)
        elif code == "ANCHOR":
            for dx, dy in ((1, 1), (1, -1)):
                cv.create_line(x - dx * (off + 6), y - dy * (off + 6),
                               x + dx * (off + 6), y + dy * (off + 6),
                               fill=color, width=3)
            arrow(down, 14)
            arrow(up, 14)
            arrow(e2, 14)
            arrow(neg(e2), 14)
        elif code == "SNUBBER":
            box(e2, "HS")
        elif code == "SWAY-BRACE":
            box(e2, hatch=True)
        elif code == "SWAY-STRUT":
            a, b = pt(e2, off), pt(e2, off + 38)
            n = (-e2[1] * 4, e2[0] * 4)
            cv.create_polygon(a[0] + n[0], a[1] + n[1], b[0] + n[0],
                              b[1] + n[1], b[0] - n[0], b[1] - n[1],
                              a[0] - n[0], a[1] - n[1], outline=color,
                              fill="", width=2)
            cv.create_oval(b[0] - 3, b[1] - 3, b[0] + 3, b[1] + 3,
                           outline=color, width=2)
        else:
            cv.create_oval(x - 10, y - 10, x + 10, y + 10, outline=color,
                           width=2)

    def support_symbol_box(self, x, y, code, color, at=None):
        """Former 3D box symbols (kept for the reference panel)."""
        cv = self.cv
        lateral = code in ("GUIDE", "BASE-GUIDE", "TRUNNION",
                           "TRUNNION-SHOE", "TRUNNION-GUIDE",
                           "RISER-CLAMP", "RISER-GUIDE")
        if at is not None:
            e1, e2 = self.support_axes(at, lateral)
        else:
            e1, e2 = (1.0, 0.0), (0.0, 1.0)
        if code in ("HANGER", "SPRING-HANGER"):
            e1, e2 = (1.0, 0.0), (0.0, 1.0)
        k = 1.3
        if at is not None:                          # X mark on the attach point
            d = 11.0 * k
            for sx, sy in ((1, 1), (1, -1)):
                vx = e1[0] * sx + e2[0] * sy
                vy = e1[1] * sx + e2[1] * sy
                n = math.hypot(vx, vy) or 1.0
                cv.create_line(x - vx / n * d, y - vy / n * d,
                               x + vx / n * d, y + vy / n * d,
                               fill=X_MARK_C, width=1, dash=(3, 3))
        r = 4.0
        if at is not None and self.solid.get():
            r = max(self.support_pipe(at)[1] * self.scale * self.zoom / 2, 4.0)

        def P(a, b, c):
            return (x + (a * e1[0] + b * e2[0]) * k,
                    y + (a * e1[1] + b * e2[1]) * k + c)

        def seg(*pts):
            flat = []
            for a, b, c in pts:
                flat += list(P(a, b, c))
            cv.create_line(*flat, fill=color, width=2, joinstyle="miter")

        def quad(p1, p2, p3, p4):
            pts = [P(*q) for q in (p1, p2, p3, p4)]
            cv.create_polygon(*[c for p in pts for c in p], outline=color,
                              fill="", width=2)

        if code == "ANCHOR":
            top = ((8, 8), (8, -8), (-8, -8), (-8, 8))
            quad(*[(a, b, -r) for a, b in top])
            quad(*[(a, b, r) for a, b in top])
            for a, b in top:
                seg((a, b, -r), (a, b, r))
            seg((-8, -8, -r), (8, 8, -r))
            seg((-8, 8, -r), (8, -8, -r))
        elif code == "SHOE":
            h = r + 3
            quad((-16, 10, h), (16, 10, h), (16, -10, h), (-16, -10, h))
            quad((-16, 10, h), (16, 10, h), (16, 10, h + 9), (-16, 10, h + 9))
            quad((-16, -10, h), (16, -10, h), (16, -10, h + 9), (-16, -10, h + 9))
        elif code in ("GUIDE", "BASE-GUIDE"):
            for d in (-1, 1):
                b = d * (r + 6)
                quad((-12, b, -r), (12, b, -r),
                     (12, b, r + 9), (-12, b, r + 9))
            if code == "BASE-GUIDE":
                quad((-14, 12, r + 11), (14, 12, r + 11),
                     (14, -12, r + 11), (-14, -12, r + 11))
        elif code == "BASE-SUPPORT":
            for d in (-1, 1):
                seg((d * 4, 4, r), (d * 4, 4, r + 14))
                seg((d * 4, -4, r), (d * 4, -4, r + 14))
            quad((-13, 10, r + 14), (13, 10, r + 14),
                 (13, -10, r + 14), (-13, -10, r + 14))
        elif code == "DUMMY-LEG":
            for a, b in ((-5, 4), (5, 4), (5, -4), (-5, -4)):
                seg((a, b, r), (a, b, r + 18))
            quad((-9, 7, r + 18), (9, 7, r + 18), (9, -7, r + 18), (-9, -7, r + 18))
        elif code == "TRUNNION":
            b0, b1 = r * 0.5, r + 16
            for a, c in ((-4, -4), (4, -4), (4, 4), (-4, 4)):
                seg((a, b0, c), (a, b1, c))
            quad((-5, b1, -5), (5, b1, -5), (5, b1, 5), (-5, b1, 5))
        elif code in ("TRUNNION-SHOE", "TRUNNION-GUIDE"):
            b0, b1 = r * 0.5, r + 11
            for a, c in ((-4, -4), (4, -4), (4, 4), (-4, 4)):
                seg((a, b0, c), (a, b1, c))
            if code == "TRUNNION-SHOE":
                quad((-10, b1 + 6, r + 4), (10, b1 + 6, r + 4),
                     (10, b1 - 6, r + 4), (-10, b1 - 6, r + 4))
                seg((-10, b1 + 6, r + 4), (-10, b1 + 6, r + 10))
                seg((10, b1 + 6, r + 4), (10, b1 + 6, r + 10))
            else:
                for d in (-1, 1):
                    seg((d * (b1 + 4), 0, -r), (d * (b1 + 4), 0, r + 10))
        elif code == "RISER-CLAMP":
            for c0 in (-9, 9):
                quad((r + 4, r + 4, c0), (r + 4, -(r + 4), c0),
                     (-(r + 4), -(r + 4), c0), (-(r + 4), r + 4, c0))
            seg((r + 4, 0, -9), (r + 20, 0, -9))
            seg((r + 4, 0, 9), (r + 20, 0, 9))
            seg((r + 20, 0, -9), (r + 20, 0, 9))
        elif code == "RISER-GUIDE":
            for d in (-1, 1):
                b = d * (r + 6)
                quad((-10, b, -15), (10, b, -15), (10, b, 15), (-10, b, 15))
        elif code == "U-BOLT":
            for d in (-1, 1):
                seg((0, d * (r + 4), -r - 2), (0, d * (r + 4), r + 9))
            quad((-8, r + 6, r + 9), (8, r + 6, r + 9),
                 (8, -(r + 6), r + 9), (-8, -(r + 6), r + 9))
        elif code == "HANGER":
            seg((0, 0, -r), (0, 0, -r - 26))
            seg((-7, 0, -r - 26), (7, 0, -r - 26))
            seg((-4, 0, -r), (0, 0, -r - 6))
            seg((4, 0, -r), (0, 0, -r - 6))
        elif code == "SPRING-HANGER":
            seg((0, 0, -r), (0, 0, -r - 8))
            seg((0, 0, -r - 8), (-5, 0, -r - 12), (5, 0, -r - 16),
                (-5, 0, -r - 20), (0, 0, -r - 24))
            seg((-8, 0, -r - 27), (8, 0, -r - 27))
        elif code == "SPRING-SUPPORT":
            quad((-7, 7, r + 3), (7, 7, r + 3), (7, -7, r + 3), (-7, -7, r + 3))
            seg((0, 0, r + 3), (0, 0, r + 12), (-5, 0, r + 15), (5, 0, r + 19),
                (-5, 0, r + 23), (0, 0, r + 26))
            seg((-8, 0, r + 29), (8, 0, r + 29))
        elif code == "AXSTOP":
            for a in (-12, 12):
                quad((a, 12, -r), (a, 12, r), (a, -12, r), (a, -12, -r))
        elif code in ("GUIDE-X", "GUIDE-Y"):
            diamond = [P(0, -9, 0), P(9, 0, 0), P(0, 9, 0), P(-9, 0, 0)]
            cv.create_polygon(*[c for p in diamond for c in p],
                              outline=color, fill="", width=2)
            cv.create_text(x, y, text=code[-1], fill=color,
                           font=self.label_bold)
        else:
            cv.create_oval(x - 12, y - 12, x + 12, y + 12,
                           outline=color, width=2)

    # ------------------------------------------------ support reference view
    def reference_code(self):
        if self.sel is not None and self.sel < len(self.supports):
            return self.supports[self.sel]["type"]
        return self.v_type_code()

    def draw_reference(self):
        """Standard shape of the support type: front and side view, name below."""
        cv = getattr(self, "ref_cv", None)
        if cv is None:
            return
        cv.delete("all")
        real_code = self.reference_code()
        kind = mdl.SUPPORT_KIND.get(real_code, "Z")
        steel = kind_color(kind)
        # legend types share the physical shape of their nearest classic type
        code = {"RESTING": "SHOE", "RIGID-HANGER": "HANGER",
                "ONLY-GUIDE": "GUIDE", "GUIDE-REST": "GUIDE",
                "DIR-STOPPER": "AXSTOP", "ONE-DIR-STOPPER": "AXSTOP",
                "3-WAY": "ANCHOR", "VARIABLE-SPRING": "SPRING-HANGER",
                "CONSTANT-SPRING": "SPRING-HANGER"}.get(real_code, real_code)
        width = max(cv.winfo_width(), 260)
        pipe, pipe_dark = "#9fb0c8", "#5d6b80"
        fx, sx = width * 0.27, width * 0.72     # centres: front, side view
        cy, r, base = 46, 15, 92                # pipe centre, radius, floor
        cv.create_text(fx, 9, text="정면 (관 단면)", fill=MUTED,
                       font=("Segoe UI", 7))
        cv.create_text(sx, 9, text="옆면 (관 길이방향)", fill=MUTED,
                       font=("Segoe UI", 7))
        cv.create_line(width / 2, 16, width / 2, base + 4, fill="#1d2740",
                       dash=(2, 3))

        def rect(x0, y0, x1, y1, fill=""):
            cv.create_rectangle(x0, y0, x1, y1, outline=steel, width=2,
                                fill=fill)

        def ln(*pts, **kw):
            cv.create_line(*pts, fill=kw.get("fill", steel),
                           width=kw.get("width", 2))

        def ground(x, half=34):
            ln(x - half, base, x + half, base, fill=MUTED, width=1)
            for i in range(-half, half, 8):
                ln(x + i, base, x + i - 5, base + 5, fill=MUTED, width=1)

        def beam_top(x, half=30):
            ln(x - half, 20, x + half, 20, fill=MUTED, width=1)
            for i in range(-half, half, 8):
                ln(x + i, 20, x + i + 5, 15, fill=MUTED, width=1)

        def spring_can(x, y0, y1):
            rect(x - 9, y0, x + 9, y1)
            zig, n = [], 6
            for i in range(n + 1):
                zig += [x + (-5 if i % 2 else 5), y0 + 2 + (y1 - y0 - 4) * i / n]
            ln(*zig, width=1)

        def shoe(front):
            if front:
                ln(fx, cy + r, fx, base - 5)
                rect(fx - 14, base - 5, fx + 14, base)
            else:
                rect(sx - 26, cy + r, sx + 26, base - 5)
                ln(sx - 30, base - 2, sx + 30, base - 2)

        # side view pipe goes behind the steel, front view pipe on top
        cv.create_rectangle(sx - 44, cy - r, sx + 44, cy + r, fill=pipe,
                            outline=pipe_dark)
        floor = code not in ("HANGER", "SPRING-HANGER")
        if floor:
            ground(fx)
            ground(sx, 48)
        else:
            beam_top(fx)
            beam_top(sx, 48)
        if code == "ANCHOR":
            rect(fx - 13, cy + r - 2, fx + 13, base, fill="#3a1f26")
            ln(fx - 13, cy + r - 2, fx + 13, base, width=1)
            ln(fx + 13, cy + r - 2, fx - 13, base, width=1)
            rect(sx - 26, cy + r - 2, sx + 26, base, fill="#3a1f26")
            for x in (sx - 30, sx + 26):              # lugs both sides
                rect(x, cy - 4, x + 4, cy + r)
        elif code in ("SHOE", "GUIDE", "BASE-GUIDE", "GUIDE-X", "GUIDE-Y",
                      "AXSTOP"):
            shoe(True)
            shoe(False)
            if code != "SHOE" and code != "AXSTOP":   # side guides
                for d in (-1, 1):
                    ln(fx + d * 20, base, fx + d * 20, base - 13,
                       fx + d * 16, base - 13)
                ln(sx - 34, base - 13, sx + 34, base - 13, width=1)
            if code == "BASE-GUIDE":
                rect(fx - 26, base - 2, fx + 26, base)
            if code == "AXSTOP":                       # stops at shoe ends
                for x in (sx - 34, sx + 30):
                    rect(x, base - 14, x + 4, base)
        elif code == "RISER-CLAMP":
            for x in (fx, sx):
                rect(x - 20, cy - r - 5, x + 20, cy - r + 3)
                rect(x - 20, cy + r - 3, x + 20, cy + r + 5)
                ln(x, cy + r + 5, x, base - 4)
                rect(x - 14, base - 4, x + 14, base)
        elif code == "RISER-GUIDE":
            for x in (fx, sx):
                for d in (-1, 1):
                    rect(x + d * (r + 7) - 3, cy - r - 8,
                         x + d * (r + 7) + 3, cy + r + 8)
                ln(x, cy + r + 8, x, base - 4)
                rect(x - 14, base - 4, x + 14, base)
        elif code in ("TRUNNION-SHOE", "TRUNNION-GUIDE"):
            for x in (fx, sx):
                cv.create_rectangle(x - 9, cy + r - 1, x + 9, base - 12,
                                    outline=steel, width=2)
                if code == "TRUNNION-SHOE":
                    rect(x - 16, base - 12, x + 16, base - 4)
                else:
                    rect(x - 21, base - 8, x - 9, base)
                    rect(x + 9, base - 8, x + 21, base)
        elif code in ("BASE-SUPPORT", "DUMMY-LEG", "TRUNNION"):
            w = 9 if code == "TRUNNION" else 7
            for x in (fx, sx):
                cv.create_rectangle(x - w, cy + r - 1, x + w, base - 4,
                                    outline=steel, width=2,
                                    dash=(4, 2) if code == "DUMMY-LEG" else "")
                rect(x - 14, base - 4, x + 14, base)
            if code == "TRUNNION":
                ln(sx - 16, cy + r + 1, sx + 16, cy + r + 1, width=3)
        elif code == "U-BOLT":
            for x, y in ((fx, cy), (sx, cy)):
                rect(x - 26, cy + r, x + 26, cy + r + 8, fill="#1b2434")
            cv.create_arc(fx - r - 4, cy - r - 4, fx + r + 4, cy + r + 4,
                          start=0, extent=180, style="arc", outline=steel,
                          width=2)
            for d in (-1, 1):
                ln(fx + d * (r + 4), cy, fx + d * (r + 4), cy + r + 12)
                ln(sx + d * 4, cy - r - 4, sx + d * 4, cy + r + 12)
            ln(sx - 4, cy - r - 4, sx + 4, cy - r - 4)
            ln(fx, cy + r + 8, fx, base, fill=MUTED, width=1)
            ln(sx, cy + r + 8, sx, base, fill=MUTED, width=1)
        elif code in ("HANGER", "SPRING-HANGER"):
            for x in (fx, sx):
                if code == "SPRING-HANGER":
                    ln(x, 20, x, 24)
                    spring_can(x, 24, 18 + 22)
                    ln(x, 40, x, cy - r - 4)
                else:
                    ln(x, 20, x, cy - r - 4)
            cv.create_oval(fx - r - 3, cy - r - 3, fx + r + 3, cy + r + 3,
                           outline=steel, width=2)
            rect(sx - 5, cy - r - 4, sx + 5, cy + r + 3)
        elif code == "SPRING-SUPPORT":
            for x in (fx, sx):
                rect(x - 14, cy + r, x + 14, cy + r + 4)
                spring_can(x, cy + r + 6, base)
        cv.create_oval(fx - r, cy - r, fx + r, cy + r, fill=pipe,
                       outline=pipe_dark)
        cv.create_oval(fx - r + 4, cy - r + 4, fx + r - 4, cy + r - 4,
                       outline=pipe_dark)
        restrain = {"ANCHOR": "6방향 고정", "Z": "수직(Z) 구속",
                    "LATERAL": "횡방향 구속", "X": "X 구속", "Y": "Y 구속",
                    "AXIAL": "축방향 구속", "AXIAL1": "축방향 단방향",
                    "SPRING": "수직 탄성 지지", "CONSTANT": "일정하중 지지",
                    "SNUBBER": "지진·풍하중 시 잠김", "SWAY": "횡방향 스프링"}
        if code in ("SNUBBER", "SWAY-BRACE", "SWAY-STRUT"):
            cv.create_text(width / 2, cy, text="(형상: 도면 심볼 참조)",
                           fill=MUTED, font=("Segoe UI", 8))
        what = " + ".join(restrain.get(k, k) for k in mdl.kind_parts(kind))
        cv.create_text(width / 2, 114,
                       text=f"{TYPE_LABEL.get(real_code, real_code)} "
                            f"({real_code}) · {what}",
                       fill=steel, font=("Segoe UI", 8, "bold"))
        # the drawing symbol of this type (stress-isometric legend)
        sy = 166
        cv.create_text(10, 134, anchor="w", text="도면 심볼", fill=MUTED,
                       font=("Segoe UI", 7))
        e1, e2 = (0.866, -0.5), (0.866, 0.5)
        cx = width / 2
        cv.create_line(cx - 60 * e1[0], sy - 60 * e1[1], cx + 60 * e1[0],
                       sy + 60 * e1[1], fill="#9fb0c8", width=4)
        self.support_symbol(cx, sy, real_code, steel, canvas=cv,
                            axes=(e1, e2))

    # ------------------------------------------------------ loop calculator
    def open_loop_calc(self):
        """Expansion loop sizing in its own window (guided cantilever)."""
        if self.loop_win is not None and self.loop_win.winfo_exists():
            self.loop_win.lift()
            self.loop_win.focus_force()
            self.loop_calc_defaults()
            return
        win = tk.Toplevel(self.root)
        win.title("루프배관 간편계산기")
        win.configure(bg="#0f1522")
        win.geometry("440x560")
        win.transient(self.root)
        self.loop_win = win
        self.lc = {name: tk.StringVar() for name in
                   ("material", "nps", "length", "t_op", "t_amb", "anchors",
                    "ratio", "sa_pct")}
        rows = (("재질", "material", MATERIALS),
                ("배관경 NPS", "nps", [f"{n:g}" for n in sorted(pt.OD_MM)]),
                ("앵커 간 거리 L (mm)", "length", None),
                ("운전/설계 온도 (°C)", "t_op", None),
                ("설치 온도 (°C)", "t_amb", None),
                ("루프 폭 W / 높이 H", "ratio", ["0.5", "1.0", "2.0"]),
                ("허용응력 SA 사용률 %", "sa_pct", None))
        form = tk.Frame(win, bg="#0f1522", padx=12, pady=10)
        form.pack(side="top", fill="x")
        for i, (label, key, values) in enumerate(rows):
            tk.Label(form, text=label, bg="#0f1522", fg=MUTED,
                     anchor="w").grid(row=i, column=0, sticky="w", pady=3)
            if values:
                w = ttk.Combobox(form, textvariable=self.lc[key],
                                 values=values, width=14,
                                 state="readonly" if key != "ratio" else
                                 "normal")
            else:
                w = tk.Entry(form, textvariable=self.lc[key], width=16,
                             bg="#131a27", fg="#e8eef7",
                             insertbackground="#e8eef7", relief="flat")
            w.grid(row=i, column=1, sticky="ew", pady=3, padx=(8, 0))
            self.lc[key].trace_add("write", lambda *_: self.loop_calc())
        form.grid_columnconfigure(1, weight=1)
        self.lc_out = tk.Text(win, height=13, bg="#0b101a", fg="#e8eef7",
                              bd=0, highlightthickness=0, wrap="word",
                              font=("Consolas", 9), padx=10, pady=8)
        self.lc_out.pack(side="top", fill="both", expand=True, padx=12)
        btns = tk.Frame(win, bg="#0f1522", pady=10)
        btns.pack(side="top", fill="x", padx=12)
        tk.Button(btns, text="선택 레그 값 가져오기", relief="flat",
                  bg="#222c40", fg="#e8eef7",
                  command=self.loop_calc_defaults).pack(side="left")
        tk.Button(btns, text="선택 레그에 루프 적용", relief="flat",
                  bg="#1f3d2b", fg="#8fd694",
                  command=self.loop_calc_apply).pack(side="right")
        self.loop_calc_defaults()

    def loop_calc_defaults(self):
        c = self.conditions()
        t = c["t_design_c"] if c["basis"] == "design" else c["t2_c"]
        length, od = 30000.0, None
        if self.base and self.edit_node is not None:
            nb = self.selected_leg()
            if nb is not None:
                length = math.dist(self.base.nodes[nb].pos,
                                   self.base.nodes[self.edit_node].pos)
                idx = self.element_between(nb, self.edit_node)
                if idx is not None:
                    od = self.base.elements[idx].sec.od
        if od is None and self.base and self.base.elements:
            od = self.base.elements[0].sec.od
        nps = pt.nps_from_od(od) if od else 6.0
        values = {"material": c["material"], "nps": f"{nps:g}",
                  "length": f"{length:.0f}", "t_op": f"{t:g}",
                  "t_amb": f"{c['t1_c']:g}",
                  "ratio": self.lc["ratio"].get() or "0.5",
                  "sa_pct": self.lc["sa_pct"].get() or "100"}
        for key, value in values.items():
            self.lc[key].set(value)
        self.loop_calc()

    def loop_calc(self):
        """dL = a L dT; each loop leg takes dL/2: H = sqrt(3 E D (dL/2) / SA)."""
        if not getattr(self, "lc_out", None):
            return
        g = {k: v.get() for k, v in self.lc.items()}
        try:
            mat = pt.MATERIALS[g["material"]]
            nps = float(g["nps"])
            D = pt.outside_diameter(nps)
            L = float(g["length"])
            t_op, t_amb = float(g["t_op"]), float(g["t_amb"])
            ratio = max(0.1, float(g["ratio"]))
            pct = max(10.0, float(g["sa_pct"])) / 100.0
            sh = pt.allowable(g["material"], t_op)
            sc = pt.allowable(g["material"], t_amb)
        except (KeyError, ValueError, TypeError) as exc:
            self.lc_text(f"입력을 확인하세요: {exc}")
            return
        E = mat["E_mpa"]
        sa = (1.25 * sc + 0.25 * sh) * pct
        dT = t_op - t_amb
        dL = mat["alpha"] * L * dT
        need = math.sqrt(3.0 * E * D * abs(dL) / 2.0 / sa) if sa > 0 else 0.0
        H = math.ceil(need / 50.0) * 50.0
        W = math.ceil(max(H * ratio, 2.5 * D) / 50.0) * 50.0
        L_off = math.sqrt(3.0 * E * D * abs(dL) / sa) if sa > 0 else 0.0
        self.lc_calc = {"H": H, "W": W}
        self.lc_text("\n".join([
            f"열팽창량  ΔL = α·L·ΔT",
            f"   = {mat['alpha']:.3g} × {L:.0f} × {dT:.0f}",
            f"   = {dL:.1f} mm",
            "",
            f"외경 D {D:.1f} mm · E {E:.0f} MPa",
            f"SA = (1.25 Sc + 0.25 Sh) × {pct * 100:.0f}%",
            f"   = (1.25×{sc:.0f} + 0.25×{sh:.0f}) → {sa:.0f} MPa",
            "",
            "루프 다리 (가이드 캔틸레버, 다리당 ΔL/2)",
            f"   H ≥ √(3·E·D·ΔL/2 / SA) = {need:.0f} mm",
            "",
            f"▶ 추천 루프  높이 H = {H:.0f} mm",
            f"            폭   W = {W:.0f} mm",
            f"   추가 배관 길이 ≈ {2 * H:.0f} mm (엘보 4개)",
            "",
            f"참고: L-벤드/오프셋으로 흡수 시 다리 ≥ {L_off:.0f} mm",
            "간이식입니다. 적용 후 [해석 실행]으로 확인하세요."]))

    def lc_text(self, text):
        self.lc_out.configure(state="normal")
        self.lc_out.delete("1.0", "end")
        self.lc_out.insert("1.0", text)
        self.lc_out.configure(state="disabled")

    def loop_calc_apply(self):
        calc = getattr(self, "lc_calc", None)
        if not calc:
            return
        if self.edit_node is None or self.selected_leg() is None:
            self.lc_text("메인 창에서 절점을 클릭해 레그를 먼저 선택하세요.\n\n"
                         + self.lc_out.get("1.0", "end"))
            return
        self.v_loop_h.set(f"{calc['H']:.0f}")
        self.v_loop_w.set(f"{calc['W']:.0f}")
        self.add_loop()

    def draw_legend(self):
        """CAESAR II style panel: code stress bands, or the displacement view."""
        cv = self.cv
        mode = self.view_mode.get()
        both = mode == "both"
        width, height = 158, {"disp": 88, "both": 178}.get(mode, 132)
        x = self.cv.winfo_width() - width - 14
        y = 14
        cv.create_rectangle(x, y, x + width, y + height, fill="#f2f4f7",
                            outline="#8a94a6")
        cv.create_text(x + 8, y + 10, anchor="w", fill="#1b2230",
                       text=("Displacement" if mode == "disp" else
                             "Code Stress + Displacement" if both else
                             "Code Stress by Percent (%)"),
                       font=("Segoe UI", 8, "bold"))
        if mode == "disp":
            peak = 0.0
            if self.report:
                peak = max(d["magnitude_mm"] for d in
                           self.report["node_displacements"])
            cv.create_line(x + 8, y + 30, x + 24, y + 30, fill=DISP_C, width=3)
            cv.create_text(x + 30, y + 30, anchor="w", fill="#1b2230",
                           text="변형 형상 (점선) · 화살표=방향",
                           font=("Segoe UI", 8))
            cv.create_text(x + 8, y + 46, anchor="w", fill="#1b2230",
                           text=f"최대 변위 {disp_text(peak)} mm",
                           font=("Segoe UI", 8))
            cv.create_text(x + 8, y + 62, anchor="w", fill="#61708a",
                           text="값 = 변위 mm (" + disp_scale(self.disp_factor)
                                + ") · ΔL = 길이변화 mm",
                           font=("Segoe UI", 8))
            return
        for i, (label, colour) in enumerate(STRESS_LEGEND):
            row_y = y + 26 + i * 16
            cv.create_rectangle(x + 8, row_y - 5, x + 24, row_y + 5,
                                fill=colour, outline="#5a6474")
            cv.create_text(x + 30, row_y, anchor="w", fill="#1b2230",
                           text=label, font=("Segoe UI", 8))
        peak = 0.0
        if self.report:
            peak = max(self.report["stress_results"][k]["ratio"] for k in
                       ("sustained_stress", "expansion_stress")) * 100.0
        if both:
            cv.create_text(x + width - 8, y + 124, anchor="e", fill="#1b2230",
                           text=f"최대 {peak:.0f} %",
                           font=("Segoe UI", 8, "bold"))
            cv.create_line(x + 8, y + 136, x + width - 8, y + 136,
                           fill="#c3cad6")
            cv.create_line(x + 8, y + 150, x + 24, y + 150, fill=DISP_C,
                           width=3)
            cv.create_text(x + 30, y + 150, anchor="w", fill="#1b2230",
                           text="변형 형상 (점선)", font=("Segoe UI", 8))
            disp_peak = (max(d["magnitude_mm"] for d in
                             self.report["node_displacements"])
                         if self.report else 0.0)
            cv.create_text(x + 8, y + 166, anchor="w", fill="#61708a",
                           text=f"최대 변위 {disp_text(disp_peak)} mm "
                                f"({disp_scale(self.disp_factor)})",
                           font=("Segoe UI", 8))
        else:
            cv.create_text(x + width - 8, y + height - 9, anchor="e",
                           fill="#1b2230", text=f"최대 {peak:.0f} %",
                           font=("Segoe UI", 8, "bold"))


SEL_C = "#ffffff"


def duration(seconds):
    """'45초', '3분 20초', '1시간 5분'."""
    s = int(round(max(seconds, 0)))
    if s < 60:
        return f"{s}초"
    if s < 3600:
        return f"{s // 60}분 {s % 60}초"
    return f"{s // 3600}시간 {(s % 3600) // 60}분"


def disp_text(value):
    """Displacement in mm, short enough for a drafting label."""
    if value >= 1000:
        return f"{value:.0f}"
    return f"{value:.1f}" if value < 100 else f"{value:.0f}"


def disp_scale(factor):
    """How the deformed shape was scaled for the drawing."""
    if factor >= 1:
        return f"×{factor:.3g}"
    return f"1 : {1.0 / factor:.0f}"


def stress_color(percent):
    for limit, colour in STRESS_BANDS:
        if percent <= limit:
            return colour
    return "#ff0000"


def seg_gap(p, a, b):
    """Distance from point p to the segment a-b (mm)."""
    ab = [b[k] - a[k] for k in range(3)]
    n2 = sum(c * c for c in ab)
    if n2 < 1e-12:
        return math.dist(p, a)
    t = max(0.0, min(1.0, sum((p[k] - a[k]) * ab[k] for k in range(3)) / n2))
    return math.dist(p, [a[k] + ab[k] * t for k in range(3)])


def nps_of(od):
    for nps, value in pt.OD_MM.items():
        if abs(value - od) < 0.5:
            return nps
    return None


def num(text, fallback):
    try:
        return float(str(text).strip())
    except (TypeError, ValueError):
        return fallback


def mix(colour, target, t):
    """Blend two #rrggbb colours: t=0 keeps colour, t=1 gives target."""
    a = [int(colour[k:k + 2], 16) for k in (1, 3, 5)]
    b = [int(target[k:k + 2], 16) for k in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(int(a[k] + (b[k] - a[k]) * t)
                                  for k in range(3))


def fmt(value, fallback):
    if value is None:
        return f"{fallback:g}"
    return f"{value:g}"


def main(argv=None):
    ap = argparse.ArgumentParser(description="PCF ISO / B31.3 desktop viewer")
    ap.add_argument("--pcf", default=None)
    ap.add_argument("--smoke", action="store_true",
                    help="build the window, analyse, report, then exit")
    args = ap.parse_args(argv)

    root = tk.Tk()
    app = App(root, args.pcf or default_pcf())
    if args.smoke:
        root.update()
        app.run()
        root.update()
        if app.model is None:
            print(f"pcf={app.name or '(none)'} no model loaded")
            root.destroy()
            return 1
        lines = [f"pcf={app.name} nodes={len(app.model.nodes)} "
                 f"elements={len(app.model.elements)} supports={len(app.supports)}",
                 f"canvas items: {len(app.cv.find_all())}"]
        lines += app.result.get("1.0", "end").strip().splitlines()[:3]
        report = "\n".join(lines)
        print(report)
        # a windowed build has no console, so leave the proof in a file too
        try:
            with open(os.path.join(tempfile.gettempdir(),
                                   "pcf-desktop-smoke.txt"), "w",
                      encoding="utf-8") as fp:
                fp.write(report)
        except OSError:
            pass
        root.destroy()
        return 0
    # open with results on screen: stress colours, movements, PASS/FAIL
    if app.base:
        root.after(300, app.run)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
