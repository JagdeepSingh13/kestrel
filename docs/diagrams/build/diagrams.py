"""Every Kestrel diagram, defined in one place.

Run `python3 docs/diagrams/build/diagrams.py` to write `src/<name>.json` (Excalidraw
skeletons), then open build.html (see server.py) to render them with Excalidraw into
`docs/diagrams/img/<name>.svg` (published) and `.excalidraw` (local only, not in git).

Style rules: one picture per idea, big enough to read on GitHub (about 920 wide, text
18 to 20), boxes that explain themselves in a line or two, short straight arrows, labels
beside arrows (never on them), plain words. Arrows connect boxes along the middle of where they overlap, so line boxes
up (same row or same column) to keep arrows straight.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path

SRC = Path(__file__).parent / "src"

YELLOW, BLUE, VIOLET, RED = "#ffec99", "#a5d8ff", "#d0bfff", "#ffc9c9"
GREEN, GRAY, ORANGE, TEAL = "#b2f2bb", "#e9ecef", "#ffd8a8", "#96f2d7"
NOTE = "#495057"


@dataclass
class Box:
    x: float
    y: float
    w: float
    h: float


@dataclass
class Diagram:
    name: str
    elements: list[dict[str, object]] = field(default_factory=list)
    boxes: dict[str, Box] = field(default_factory=dict)
    clean: bool = False
    """Clean style: straight lines, Helvetica, square cards (see `card`)."""

    def card(
        self,
        id: str,
        x: float,
        y: float,
        w: float,
        h: float,
        title: str,
        body: str,
        *,
        planned: bool = False,
    ) -> None:
        """A box with a title, a dotted rule under it, and a few lines of plain words.
        Planned parts get a dashed border."""
        self.boxes[id] = Box(x, y, w, h)
        self.elements.append(
            {
                "type": "rectangle",
                "id": id,
                "x": x,
                "y": y,
                "width": w,
                "height": h,
                "backgroundColor": "#ffffff",
                "fillStyle": "solid",
                "strokeStyle": "dashed" if planned else "solid",
            }
        )
        self.text(x + 18, y + 14, title, size=26, color="#1e1e1e")
        self.elements.append(
            {
                "type": "line",
                "x": x + 18,
                "y": y + 56,
                "width": w - 36,
                "height": 0,
                "points": [[0, 0], [w - 36, 0]],
                "strokeStyle": "dotted",
            }
        )
        self.text(x + 18, y + 68, body, size=19, color="#343a40")

    def cell(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        text: str,
        *,
        planned: bool = False,
        gray: bool = False,
    ) -> None:
        """A plain box of words (for grids). Planned: dashed border. Gray: does not apply."""
        self.elements.append(
            {
                "type": "rectangle",
                "x": x,
                "y": y,
                "width": w,
                "height": h,
                "backgroundColor": "#f1f3f5" if gray else "#ffffff",
                "fillStyle": "solid",
                "strokeStyle": "dashed" if planned else "solid",
            }
        )
        self.text(x + 16, y + 16, text, size=19, color="#868e96" if gray else "#343a40")

    def circle(self, id: str, cx: float, cy: float, r: float, title: str, body: str) -> None:
        """The model, in the middle of a harness picture."""
        self.boxes[id] = Box(cx - r, cy - r, 2 * r, 2 * r)
        self.elements.append(
            {
                "type": "ellipse",
                "id": id,
                "x": cx - r,
                "y": cy - r,
                "width": 2 * r,
                "height": 2 * r,
                "backgroundColor": "#d0ebff",
                "fillStyle": "solid",
            }
        )
        self.text(cx - 9 * len(title), cy - 70, title, size=34, color="#1e1e1e")
        self.text(cx - 115, cy - 10, body, size=19, color="#343a40")

    def box(
        self,
        id: str,
        x: float,
        y: float,
        w: float,
        h: float,
        color: str,
        text: str,
        *,
        shape: str = "rectangle",
        size: int = 20,
    ) -> None:
        self.boxes[id] = Box(x, y, w, h)
        self.elements.append(
            {
                "type": shape,
                "id": id,
                "x": x,
                "y": y,
                "width": w,
                "height": h,
                "backgroundColor": color,
                "fillStyle": "solid",
                "roundness": {"type": 3},
                "label": {"text": text, "fontSize": size},
            }
        )

    def title(self, x: float, y: float, text: str) -> None:
        """A heading over a part of the picture."""
        self.text(x, y, text, size=22, color="#1e1e1e")

    def text(self, x: float, y: float, text: str, size: int = 18, color: str = NOTE) -> None:
        self.elements.append(
            {"type": "text", "x": x, "y": y, "text": text, "fontSize": size, "strokeColor": color}
        )

    def arrow(
        self, a: str, b: str, label: str | None = None, *, shift: float = 0, dashed: bool = False
    ) -> None:
        """Straight arrow from box a to box b, through the middle of their overlap."""
        p, q = self.boxes[a], self.boxes[b]
        gap = 3
        if q.y >= p.y + p.h or q.y + q.h <= p.y:  # one above the other
            x = (max(p.x, q.x) + min(p.x + p.w, q.x + q.w)) / 2 + shift
            down = q.y >= p.y + p.h
            y0 = p.y + p.h + gap if down else p.y - gap
            y1 = q.y - gap if down else q.y + q.h + gap
            start, end = (x, y0), (x, y1)
            label_at = (x + 12, (y0 + y1) / 2 - 12)
        else:  # side by side
            y = (max(p.y, q.y) + min(p.y + p.h, q.y + q.h)) / 2 + shift
            right = q.x >= p.x + p.w
            x0 = p.x + p.w + gap if right else p.x - gap
            x1 = q.x - gap if right else q.x + q.w + gap
            start, end = (x0, y), (x1, y)
            label_at = ((x0 + x1) / 2 - 5 * len(label or ""), y + (10 if shift > 0 else -32))
        dx, dy = end[0] - start[0], end[1] - start[1]
        self.elements.append(
            {
                "type": "arrow",
                "x": start[0],
                "y": start[1],
                "width": dx or 1,
                "height": dy or 1,
                "start": {"id": a},
                "end": {"id": b},
                "strokeStyle": "dashed" if dashed else "solid",
            }
        )
        if label:
            self.text(*label_at, label)

    def save(self) -> None:
        elements = self.elements
        if self.clean:
            for e in elements:
                e["roughness"] = 0
                e["fontFamily"] = 2
                if e["type"] == "rectangle":
                    e.pop("roundness", None)
                label = e.get("label")
                if isinstance(label, dict):
                    label["fontFamily"] = 2
        (SRC / f"{self.name}.json").write_text(json.dumps(elements, indent=1))


def harness() -> Diagram:
    """README top: what Kestrel adds around the model, as one loop."""
    d = Diagram("harness", clean=True)
    d.text(0, -70, "What Kestrel adds around the model", size=34, color="#1e1e1e")
    d.card(
        "context",
        340,
        0,
        360,
        150,
        "Context",
        "agent instructions, your task,\nthe conversation, fitted into\nthe model's 16K window",
    )
    d.card(
        "results",
        780,
        0,
        340,
        150,
        "Results back",
        "tool output returns to the\ncontext, marked as untrusted\ndata, never as orders",
    )
    d.card(
        "action", 780, 210, 340, 120, "Action", "files, shell, Python, ask you;\nMCP servers later"
    )
    d.card(
        "safety",
        780,
        390,
        340,
        150,
        "Repair + safety",
        "fixes broken calls, checks\narguments, asks before\nrisky ones; one folder",
    )
    d.circle("model", 520, 465, 150, "Model", "thinks, then decides:\nanswer, or ask for a tool")
    d.card(
        "control",
        0,
        390,
        300,
        150,
        "Control",
        "step, token and time\nbudgets; a watchdog\nstops loops",
    )
    d.card(
        "next",
        0,
        690,
        300,
        150,
        "Step up",
        "hand a stuck step to a\nbigger model, then step\nback down",
        planned=True,
    )
    d.card(
        "persist",
        340,
        690,
        360,
        150,
        "Run log",
        "every step written to a file\nas it happens, secrets\nremoved",
    )
    d.card(
        "observe",
        780,
        690,
        340,
        150,
        "Inspect + replay",
        "/trace shows a run step by\nstep; replay a run without\nthe model",
    )
    d.arrow("context", "model")
    d.arrow("control", "model", dashed=True)
    d.arrow("model", "safety", "tool call")
    d.arrow("safety", "action")
    d.arrow("action", "results")
    d.arrow("results", "context")
    d.arrow("model", "persist", "every step", dashed=True)
    d.arrow("persist", "observe")
    d.arrow("next", "control", "next", dashed=True)
    d.text(0, 880, "solid border: built today      dashed border: next", size=18)
    return d


def three_parts() -> Diagram:
    """README: an agent is a model, a harness and context."""
    d = Diagram("three-parts", clean=True)
    d.text(0, -70, "An agent = model + harness + context", size=34, color="#1e1e1e")
    d.card(
        "model",
        0,
        0,
        300,
        160,
        "Model",
        "you pick it: qwen3, gemma,\nllama; it runs in Ollama\nor LM Studio, not Kestrel",
    )
    d.text(318, 55, "+", size=40, color="#1e1e1e")
    d.card(
        "harness",
        360,
        0,
        320,
        160,
        "Harness = Kestrel",
        "what the model sees, what\nit may do, what gets\nchecked and recorded",
    )
    d.text(698, 55, "+", size=40, color="#1e1e1e")
    d.card(
        "context",
        740,
        0,
        300,
        160,
        "Context",
        "your agent file (instructions,\ntools, limits) and the files\nin the workspace",
    )
    d.text(0, 190, "The model only thinks and decides. Everything else is the harness.", size=19)
    return d


def improve_grid() -> Diagram:
    """README: which part can get better, and who decides."""
    d = Diagram("improve-grid", clean=True)
    d.text(0, -70, "What can get better, and who decides", size=34, color="#1e1e1e")
    cols = ["Model", "Harness", "Context"]
    rows = ["By hand", "With your OK", "Automatic"]
    x0, y0, w, h, gap = 190, 50, 300, 120, 20
    for i, c in enumerate(cols):
        d.text(x0 + i * (w + gap) + 16, 0, c, size=26, color="#1e1e1e")
    for j, r in enumerate(rows):
        d.text(0, y0 + j * (h + gap) + 44, r, size=22, color="#1e1e1e")
    xs = [x0 + i * (w + gap) for i in range(3)]
    ys = [y0 + j * (h + gap) for j in range(3)]
    d.cell(
        xs[0],
        ys[0],
        w,
        h,
        "switch models with /model;\nlater: fine-tune a model\non your own best runs",
    )
    d.cell(
        xs[0],
        ys[1],
        w,
        2 * h + gap,
        "not on a laptop:\nretraining a model is slow\nand costly, so a person\nalways starts it",
        gray=True,
    )
    d.cell(xs[1], ys[0], w, h, "edit an agent's limits and\npermissions after reading\n/trace")
    d.cell(
        xs[1],
        ys[1],
        w,
        h,
        "autotune tries settings on\nyour tests and proposes the\nbest ones for your model",
        planned=True,
    )
    d.cell(
        xs[1],
        ys[2],
        w,
        h,
        "inside one run: repair\nbroken calls (built); step\nup when stuck (next)",
    )
    d.cell(xs[2], ys[0], w, h, "edit the agent file's\ninstructions and tools")
    d.cell(
        xs[2], ys[1], w, h, "/keep a run as a test;\nturn a good run into a\nrecipe", planned=True
    )
    d.cell(xs[2], ys[2], w, h, "memory that grows across\nruns", planned=True)
    d.text(
        0,
        ys[2] + h + 30,
        "solid border: built today      dashed border: planned      gray: not Kestrel's job",
        size=18,
    )
    return d


def trace_levels() -> Diagram:
    """README + docs: step inside run inside session."""
    d = Diagram("trace-levels", clean=True)
    d.text(0, -70, "What gets recorded: steps, runs, sessions", size=34, color="#1e1e1e")
    d.card(
        "session",
        0,
        0,
        1040,
        580,
        "Session",
        "one shell conversation; links all its runs (planned)",
        planned=True,
    )
    d.card(
        "run",
        30,
        120,
        980,
        280,
        "Run 1",
        "one task from start to finish; one log file, written as it happens",
    )
    steps = ["task\nreceived", "model call\n+ reply", "tool call\n+ result", "final\nanswer"]
    for i, t in enumerate(steps):
        d.box(f"s{i}", 60 + i * 240, 240, 190, 110, "#ffffff", t, size=19)
    for i in range(3):
        d.arrow(f"s{i}", f"s{i + 1}")
    d.text(60, 360, "step: one thing that happened, in order (exact model input: planned)", size=18)
    d.card("run2", 30, 430, 980, 110, "Run 2", "another message in the same conversation")
    return d


def improve_loop() -> Diagram:
    """README: how an agent gets better, one turn of the loop."""
    d = Diagram("improve-loop", clean=True)
    d.text(0, -70, "How an agent gets better on your laptop", size=34, color="#1e1e1e")
    cw, ch = 330, 150
    d.card("run", 0, 0, cw, ch, "1. Run", "give the agent a task\nin the workspace")
    d.card(
        "feedback",
        400,
        0,
        cw,
        ch,
        "2. Feedback",
        "did it work? you say so,\nor a check does",
        planned=True,
    )
    d.card(
        "look", 800, 0, cw, ch, "3. Look inside", "/trace shows every step:\nwhere did it go wrong?"
    )
    d.card(
        "keep",
        800,
        280,
        cw,
        ch,
        "4. Keep as a test",
        "/keep saves the task and\nthe check you want",
        planned=True,
    )
    d.card(
        "change",
        400,
        280,
        cw,
        ch,
        "5. Change",
        "agent file, settings, or\na bigger model for that step",
    )
    d.card(
        "recheck",
        0,
        280,
        cw,
        ch,
        "6. Run the tests",
        "fixed it, without breaking\nthe older tests?",
        planned=True,
    )
    d.arrow("run", "feedback")
    d.arrow("feedback", "look")
    d.arrow("look", "keep")
    d.arrow("keep", "change")
    d.arrow("change", "recheck")
    d.arrow("recheck", "run")
    d.text(380, 192, "you approve every change", size=20, color="#1e1e1e")
    d.text(0, 470, "solid border: built today      dashed border: planned", size=18)
    return d


def overview() -> Diagram:
    """README: the whole of Kestrel on one page."""
    d = Diagram("overview")
    d.box(
        "you",
        0,
        0,
        420,
        110,
        BLUE,
        "Where you type\nthe Kestrel shell: talk to an agent\nthat uses tools; /trace a run",
    )
    d.box(
        "log",
        500,
        0,
        420,
        110,
        YELLOW,
        "Run log\nevery step saved, secrets removed;\n/trace shows it as a timeline",
    )
    d.box(
        "loop",
        0,
        170,
        920,
        110,
        VIOLET,
        "Agent loop + memory\nask the model, run the tools it asks for, show it the results, repeat;\nkeeps the conversation inside the model's small window",
    )
    d.box(
        "rel",
        0,
        340,
        420,
        110,
        ORANGE,
        "Reliability (M4, next)\nfixes small models' broken tool calls,\nstops loops",
    )
    d.box(
        "tools",
        500,
        340,
        420,
        110,
        RED,
        "Tools + safety\nfiles, shell, Python, ask you;\nasks before risky actions",
    )
    d.box(
        "prov",
        0,
        510,
        420,
        110,
        GREEN,
        "Providers\none HTTP client for every backend;\nstreams replies, keeps thinking apart",
    )
    d.box("ws", 500, 510, 420, 110, YELLOW, "workspace/\nthe only folder agents can touch")
    d.box(
        "back",
        0,
        680,
        420,
        110,
        GRAY,
        "Backend on your machine\nOllama, LM Studio, llama.cpp, mlx-lm, vLLM\nruns the model",
        size=18,
    )
    d.arrow("you", "loop")
    d.arrow("loop", "log", "every step", dashed=True)
    d.arrow("loop", "rel")
    d.arrow("loop", "tools")
    d.arrow("rel", "prov")
    d.arrow("tools", "ws")
    d.arrow("prov", "back")
    return d


def providers() -> Diagram:
    """How one message reaches the model, and how /doctor finds backends."""
    d = Diagram("providers")
    d.title(0, -50, "Answering one message")
    steps = [
        ("1. You type a message", YELLOW),
        ("2. Kestrel turns the conversation\ninto the backend's JSON format", BLUE),
        ("3. Sent to the backend\nPOST /v1/chat/completions", BLUE),
        ("4. The reply streams back in pieces;\nthinking is kept apart from the answer", GREEN),
        ("5. Shown live; the last piece\nholds the complete reply", GREEN),
    ]
    for i, (text, color) in enumerate(steps):
        d.box(f"s{i}", 0, i * 150, 420, 100, color, text, size=18)
        if i:
            d.arrow(f"s{i - 1}", f"s{i}")
    d.title(500, -50, "Finding backends: /doctor")
    d.box(
        "doc",
        500,
        0,
        420,
        100,
        BLUE,
        "/doctor asks every known port\nat the same time (1.5 s limit)",
        size=18,
    )
    d.box(
        "ports",
        500,
        160,
        420,
        190,
        GRAY,
        "Ollama :11434\nLM Studio :1234\nllama.cpp or mlx-lm :8080\n(asks /props to tell them apart)\nvLLM :8000",
        size=18,
    )
    d.box(
        "table",
        500,
        410,
        420,
        140,
        GREEN,
        "A table: running or not,\nwhich models each one has,\nwarnings (Ollama's 4K default,\nREMOTE = data leaves your machine)",
        size=18,
    )
    d.arrow("doc", "ports")
    d.arrow("ports", "table")
    d.text(
        500,
        600,
        "If a backend is not up yet, Kestrel retries the\nconnection twice. A reply that already started\nis never silently repeated.",
        18,
    )
    return d


def shell() -> Diagram:
    """How the shell handles each line you type (M3.5: every message is an agent turn)."""
    d = Diagram("shell", clean=True)
    d.text(0, -70, "What happens to each line you type", size=34, color="#1e1e1e")
    d.card(
        "type",
        0,
        0,
        380,
        150,
        "You type",
        "a message or a /command;\n/ lists matching commands,\nup arrow recalls old lines",
    )
    d.card(
        "cmd",
        560,
        0,
        400,
        150,
        "Command",
        "/agent  /model  /trace  /tools\n/clear  /think  /doctor  /help\nruns at once, no model call",
    )
    d.card(
        "turn",
        0,
        250,
        380,
        180,
        "Agent turn",
        "the agent gets the whole\nconversation and its tools;\nthe model decides whether\nit needs a tool",
    )
    d.card(
        "tools",
        560,
        250,
        400,
        180,
        "Tools",
        "one line per call, short\nresult under it; risky ones\nask first with a menu:\nYes, Yes this turn, No",
    )
    d.card(
        "answer",
        0,
        530,
        380,
        150,
        "Answer",
        "streams in as formatted text;\nEsc stops the turn at any\nmoment",
    )
    d.card(
        "kept",
        0,
        780,
        380,
        180,
        "Kept",
        "the turn and its tool results\njoin the conversation; a\nstopped or failed turn is\nrolled back",
    )
    d.card(
        "log",
        560,
        780,
        400,
        180,
        "Run log",
        "each message is one run\nwith its own log file;\n/trace shows it step by step",
    )
    d.arrow("type", "cmd", "starts with /")
    d.arrow("type", "turn", "anything else")
    d.arrow("turn", "tools", "if needed")
    d.arrow("turn", "answer")
    d.arrow("answer", "kept")
    d.arrow("kept", "log", "logged", dashed=True)
    d.text(
        0,
        1000,
        "The input box stays at the bottom the whole time; you can type ahead while a turn runs.",
        size=18,
    )
    return d


def agent_run() -> Diagram:
    """One agent run: the loop, the window, and the checks before every tool."""
    d = Diagram("agent-run")
    d.box("task", 0, 0, 420, 90, YELLOW, "Your message\ncount the lines in every .py file", size=18)
    d.box(
        "ctx",
        0,
        150,
        420,
        130,
        ORANGE,
        "Fit the conversation into the window\nalways keeps the task and the latest step;\nempties old tool results first,\nthen drops the oldest steps",
        size=18,
    )
    d.box("ask", 0, 340, 420, 90, BLUE, "Ask the model\n(the reply streams in live)", size=18)
    d.box("q", 70, 490, 280, 150, VIOLET, "Did it ask\nfor a tool?", shape="diamond")
    d.box("answer", 0, 710, 420, 90, GREEN, "No: its reply is the answer", size=18)
    d.box(
        "result",
        540,
        150,
        380,
        130,
        GREEN,
        "Result added to the conversation,\nmarked untrusted (data, not orders)",
        size=18,
    )
    d.box(
        "run",
        540,
        440,
        380,
        250,
        RED,
        "Yes: run it, after checks\n\n1. known tool, right argument types\n2. permission: allow, ask you, or deny\n3. path stays inside workspace/\n4. time limit and output cap\n\nany failure comes back as ERROR",
        size=18,
    )
    d.arrow("task", "ctx")
    d.arrow("ctx", "ask")
    d.arrow("ask", "q")
    d.arrow("q", "answer")
    d.arrow("q", "run")
    d.arrow("run", "result")
    d.arrow("result", "ctx", "next step")
    d.text(
        540,
        730,
        "Also stops when out of steps, tokens\nor time, or on Ctrl-C. Every box\nwrites a line to the run log.",
        18,
    )
    return d


def run_log() -> Diagram:
    """How every step gets recorded, and what the record is used for."""
    d = Diagram("run-log")
    d.box("loop", 0, 60, 260, 120, VIOLET, "Agent loop\nannounces\neach step", size=18)
    d.box(
        "bus", 320, 40, 220, 160, YELLOW, "Event bus\nhands every step\nto each listener", size=18
    )
    d.box("screen", 660, 0, 260, 100, BLUE, "Screen\nshows it live", size=18)
    d.box("writer", 660, 150, 260, 110, RED, "Log writer\nremoves secrets first", size=18)
    d.box(
        "file",
        660,
        330,
        260,
        130,
        YELLOW,
        "Run log file\none line per step,\nwritten instantly",
        size=18,
    )
    d.box(
        "replay",
        280,
        330,
        260,
        130,
        GREEN,
        "Replay\nthe same run without\nthe model (tests)",
        size=18,
    )
    d.box("trace", 660, 530, 260, 100, GREEN, "/trace\na readable timeline", size=18)
    d.arrow("loop", "bus")
    d.arrow("bus", "screen", "listener")
    d.arrow("bus", "writer", "listener", shift=10)
    d.arrow("writer", "file")
    d.arrow("file", "replay")
    d.arrow("file", "trace")
    return d


def tools_and_safety() -> Diagram:
    """Agents are files; tools are guarded."""
    d = Diagram("tools-and-safety")
    d.box(
        "file",
        0,
        0,
        420,
        170,
        YELLOW,
        "An agent file (YAML)\nname: counter\ntools: [list_dir, read_file, write_file]\npermissions:\n  write_file: confirm",
        size=18,
    )
    d.box(
        "load",
        0,
        230,
        420,
        130,
        VIOLET,
        "Checked when loaded\nunknown settings or tools refused;\nlooser permissions need --trust-agent",
        size=18,
    )
    d.box(
        "run",
        0,
        420,
        420,
        110,
        BLUE,
        "each message uses the agent's\ninstructions, tools and limits",
        size=18,
    )
    d.box(
        "tools",
        540,
        0,
        380,
        220,
        GREEN,
        "Tools\nlist, read, search files\nwrite, append, edit\n(overwrite and edit ask)\nrun_shell, python_exec (always ask)\nask_user",
        size=18,
    )
    d.box(
        "safety",
        540,
        260,
        380,
        270,
        RED,
        "Safety on every call\nonly workspace/ (paths outside,\nincluding via shortcuts, refused)\ncommands: time limit, output cap,\nno secret environment variables\noutput marked untrusted\n(not a sandbox, so they ask first)",
        size=18,
    )
    d.arrow("file", "load")
    d.arrow("load", "run")
    d.arrow("run", "safety", "every call")
    d.arrow("safety", "tools", "guards")
    return d


def core_types() -> Diagram:
    d = Diagram("core-types")
    d.box("call", 0, 0, 300, 100, RED, "ToolCall\nid, name, arguments")
    d.box(
        "msg", 0, 170, 300, 120, BLUE, "Message\nrole + content\n+ tool calls + reasoning", size=18
    )
    d.box(
        "spec",
        0,
        360,
        300,
        120,
        ORANGE,
        "ToolSpec\na tool's name +\nJSON schema of arguments",
        size=18,
    )
    d.box(
        "prov",
        390,
        170,
        240,
        310,
        VIOLET,
        "Provider\n(any backend)\n\nchat()\nstream()\nlist_models()",
    )
    d.box(
        "resp", 720, 170, 300, 120, GREEN, "ModelResponse\nthe full reply\n+ token usage", size=18
    )
    d.box(
        "chunk",
        720,
        360,
        300,
        120,
        GREEN,
        "StreamChunk\na piece of the reply;\nthe last holds it all",
        size=18,
    )
    d.arrow("call", "msg", "inside")
    d.arrow("msg", "prov", "in")
    d.arrow("spec", "prov", "in")
    d.arrow("prov", "resp", "out")
    d.arrow("prov", "chunk", "out")
    return d


def reliability() -> Diagram:
    """M4: where repair, profile and the watchdog sit around the agent loop."""
    d = Diagram("reliability", clean=True)
    d.text(0, -70, "Making small models' tool calls reliable", size=34, color="#1e1e1e")
    d.card(
        "provider",
        0,
        0,
        360,
        180,
        "Provider",
        "talks to the backend; a broken\ntool call comes back as raw\ntext instead of ending\nthe run",
    )
    d.card(
        "repair",
        460,
        0,
        360,
        180,
        "Repair",
        "finds the calls in the reply,\nfixes JSON, names and\nescaped text; one call per\nstep; asks again twice",
    )
    d.card(
        "loop",
        920,
        0,
        320,
        180,
        "Agent loop",
        "runs the checked call\nthrough the safety gate,\nfeeds the result back",
    )
    d.card(
        "profile",
        0,
        290,
        360,
        180,
        "Profile",
        "what this model can do:\nnative tools, JSON schema,\nreal window, thinking off;\n/profile shows it",
    )
    d.card(
        "log",
        460,
        290,
        360,
        180,
        "Run log",
        "the exact prompt of every\nstep and every repair;\n/report-failure turns a\nbad step into a test",
    )
    d.card(
        "watch",
        920,
        290,
        320,
        210,
        "Watchdog",
        "same call again and again,\nback and forth, no new\nresults, errors in a row,\nsays it will act but doesn't",
    )
    d.card(
        "stuck",
        920,
        580,
        320,
        150,
        "When stuck",
        "warn first, then stop with\nthe reason; next: step up\nto a bigger model",
        planned=True,
    )
    d.arrow("provider", "repair", "reply")
    d.arrow("repair", "loop", "checked")
    d.arrow("profile", "provider", "mode, window")
    d.arrow("repair", "log", "every fix", dashed=True)
    d.arrow("loop", "watch", "each step")
    d.arrow("watch", "stuck", "stuck")
    d.text(0, 770, 'M4.5 will plug a bigger model into "When stuck".', size=18)
    return d


def repair_steps() -> Diagram:
    """M4: the repair pipeline as numbered steps."""
    d = Diagram("repair-steps", clean=True)
    d.text(0, -70, "What repair does to every model reply", size=34, color="#1e1e1e")
    steps = [
        (
            "1. Find the calls",
            "in the tool-call field, or in\nthe text: ```json blocks,\n<tool_call> tags, bare JSON",
        ),
        (
            "2. Fix the JSON",
            "trailing commas, single\nquotes, missing brackets,\narguments sent as a string",
        ),
        ("3. Fix the name", "read-file to read_file;\nonly when exactly one\ntool is that close"),
        ("4. Check arguments", 'against the tool\'s schema;\n"5" becomes 5'),
        (
            "5. Fix escaped text",
            "literal \\n in a file's text\nbecomes real new lines;\nonly on text arguments",
        ),
        (
            "6. One call per step",
            "only the first call runs,\nso the model cannot guess\nthe result of the next",
        ),
    ]
    w, h, gx, gy = 380, 190, 40, 40
    for i, (title, body) in enumerate(steps):
        col, row = i % 3, i // 3
        d.card(f"s{i}", col * (w + gx), row * (h + gy), w, h, title, body)
    d.card(
        "fail",
        0,
        2 * (h + gy) + 30,
        3 * w + 2 * gx,
        150,
        "Still broken?",
        'the model gets a short note with the error and that tool\'s schema, and tries again\n(twice per step). Then the watchdog hears "stuck". Every fix is written to the run log.',
    )
    return d


def research() -> Diagram:
    """M4.1: one research tool; Kestrel runs the pipeline, the model asks."""
    d = Diagram("research", clean=True)
    d.text(0, -70, "Web research as one tool", size=34, color="#1e1e1e")
    d.card(
        "agent",
        0,
        0,
        300,
        180,
        "Agent (small model)",
        'only writes the question:\nresearch("...");\nyou approve the first\nweb call of the turn',
    )
    d.card(
        "search",
        400,
        0,
        300,
        180,
        "1. Search",
        "DuckDuckGo's plain HTML\nresults page; one query\nper call (SearXNG later)",
    )
    d.card(
        "fetch",
        800,
        0,
        320,
        180,
        "2. Fetch 3 pages",
        "only links from the search\n(or pasted by you); public\naddresses only; size and\ntime caps; page to text",
    )
    d.card(
        "summ",
        800,
        290,
        320,
        200,
        "3. Summarize",
        "a second call to the same\nmodel; pages marked as\nuntrusted data; answer\nonly from them, cite [n]",
    )
    d.card(
        "result",
        400,
        290,
        300,
        200,
        "4. Result",
        "short answer with [1] [2]\nand a sources list Kestrel\nwrites itself; marked\nuntrusted for the agent",
    )
    d.card(
        "log",
        0,
        290,
        300,
        200,
        "Run log",
        "every query, URL, block\nreason, page text and the\nsummary prompt: /trace\nshows what was read",
    )
    d.arrow("agent", "search", "question")
    d.arrow("search", "fetch", "links")
    d.arrow("fetch", "summ", "page text")
    d.arrow("summ", "result", "answer")
    d.arrow("result", "agent", "tool result")
    d.arrow("result", "log", "logged", dashed=True)
    d.text(
        0, 560, "The small model never manages a sub-agent and never picks a URL itself.", size=18
    )
    return d


def ladder() -> Diagram:
    """M4.5: step up only when stuck, then back down."""
    d = Diagram("ladder", clean=True)
    d.text(0, -70, "The model ladder: step up only when stuck", size=34, color="#1e1e1e")
    d.card(
        "loop",
        0,
        0,
        340,
        180,
        "Agent loop",
        "each step asks the current\nrung's model; trims the\nconversation to that\nmodel's window",
    )
    d.card(
        "watch",
        0,
        290,
        340,
        200,
        "Watchdog: stuck?",
        "repeats, no progress,\nfailed calls in a row,\nrepairs used up; warnings\nand nudges come first",
    )
    d.card(
        "small",
        560,
        580,
        380,
        170,
        "Rung 1: small, local",
        "e.g. qwen3:4b; fast;\nevery step starts here",
    )
    d.card(
        "mid",
        560,
        290,
        380,
        200,
        "Rung 2: bigger, local",
        "e.g. qwen3:8b, thinking on\nfor the stuck step; sees the\nconversation plus a short\nnote on what failed",
    )
    d.card(
        "cloud",
        560,
        0,
        380,
        200,
        "Rung 3: OpenRouter",
        "only if the agent allows\ncloud and you say yes; gets\nthe task and the failing\nstep, secrets removed",
    )
    d.arrow("loop", "watch", "each step")
    d.arrow("watch", "mid", "step up")
    d.arrow("small", "mid", "stuck", shift=-60)
    d.arrow("mid", "small", "one good step: back down", shift=60)
    d.arrow("mid", "cloud", "still stuck")
    d.text(
        0,
        800,
        "At most 2 step-ups per run. /trace shows which model did each step and why.",
        size=18,
    )
    return d


def sessions_mcp() -> Diagram:
    """M5: saved sessions and MCP tools around the shell."""
    d = Diagram("sessions-mcp", clean=True)
    d.text(0, -70, "Saved sessions and MCP tools", size=34, color="#1e1e1e")
    d.card(
        "session",
        0,
        0,
        340,
        200,
        "Session file",
        "one per conversation, in a\nlocal database; saved after\neach answer, secrets removed;\n/resume picks one up",
    )
    d.card(
        "shell",
        440,
        0,
        340,
        200,
        "Shell and agent loop",
        "each message is a turn;\nthe agent lists which MCP\ntools it may use, by name",
    )
    d.card(
        "hub",
        880,
        0,
        340,
        200,
        "MCP hub",
        "keeps the servers running\nbetween messages, in the\nbackground; starts only the\nones the agent uses",
    )
    d.card(
        "log",
        440,
        310,
        340,
        180,
        "Run logs",
        "each run carries its session\nid: /trace session lists a\nconversation's runs",
    )
    d.card(
        "servers",
        880,
        310,
        340,
        200,
        "MCP servers",
        "defined only in your config\n(e.g. filesystem, git);\ntheir output is untrusted;\nasks first unless allowed",
    )
    d.arrow("shell", "session", "save")
    d.arrow("shell", "hub", "tool call")
    d.arrow("hub", "servers", "stdio or HTTP")
    d.arrow("shell", "log", "events")
    return d


def coder() -> Diagram:
    """M5.5: the coder agent, its repo folder and its tools ."""
    d = Diagram("coder", clean=True)
    d.text(0, -70, "The coder agent", size=34, color="#1e1e1e")
    d.card(
        "repo",
        0,
        0,
        340,
        220,
        "Your repo",
        "Run kestrel code in the\nproject folder. File tools\nuse paths relative to\nthat folder.",
    )
    d.card(
        "agent",
        440,
        0,
        340,
        220,
        "Coder agent",
        "map, read, edit, test,\nread failures, fix; done\nwhen the tests pass or\nthe steps run out",
    )
    d.card(
        "tools",
        880,
        0,
        340,
        220,
        "Code tools",
        "repo map (outline that fits\nthe window); git status and\ndiff, read-only; edits ask\nfirst, as now",
    )
    d.card(
        "tests",
        440,
        330,
        340,
        220,
        "Test runner",
        "command from the agent\nfile, or Python found on its\nown; asks first; the model\nsees only the failures",
    )
    d.card(
        "log",
        880,
        330,
        340,
        220,
        "Run log",
        "every edit and the full\ntest output are kept, so\nthe short version can be\nchecked against it",
    )
    d.arrow("repo", "agent", "jail")
    d.arrow("agent", "tools", "calls")
    d.arrow("agent", "tests", "run tests")
    d.arrow("tests", "log", "raw output")
    return d


def evaluation() -> Diagram:
    """Paired trials, independent grading and an example outcome."""
    d = Diagram("evaluation", clean=True)
    d.card(
        "task",
        0,
        0,
        280,
        164,
        "1. Pick a task",
        "Five quick fixes, three\npractice projects or two\nreserved projects.",
    )
    d.card(
        "run",
        320,
        0,
        280,
        164,
        "2. Run each agent",
        "Same local model, fresh\nfiles and equal limits.\nOne attempt at a time.",
    )
    d.card(
        "grade",
        640,
        0,
        280,
        164,
        "3. Grade the files",
        "Check old behavior, the\nreported issue and cases\nthe model never saw.",
    )
    d.card(
        "example",
        640,
        220,
        280,
        164,
        "Example",
        "A fix passes the example\nbut fails a hidden case.\nThe task stays unsolved.",
    )
    d.card(
        "report",
        320,
        220,
        280,
        164,
        "4. Save results",
        "Keep the verdict, tool\nerrors, tokens and trace\nfor each attempt.",
    )
    d.card(
        "compare",
        0,
        220,
        280,
        164,
        "5. Compare",
        "Match completed tasks.\nShow gains, losses and\nthe cost of each change.",
    )
    d.arrow("task", "run")
    d.arrow("run", "grade")
    d.arrow("grade", "example")
    d.arrow("example", "report")
    d.arrow("report", "compare")
    return d


def all_diagrams() -> list[Diagram]:
    return [
        harness(),
        three_parts(),
        improve_grid(),
        trace_levels(),
        improve_loop(),
        overview(),
        providers(),
        shell(),
        agent_run(),
        run_log(),
        tools_and_safety(),
        core_types(),
        reliability(),
        repair_steps(),
        research(),
        ladder(),
        sessions_mcp(),
        coder(),
        evaluation(),
    ]


def generate() -> None:
    """Generate the local preview inputs from the diagram definitions."""
    SRC.mkdir(exist_ok=True)
    for old in SRC.glob("*.json"):
        old.unlink()  # drop skeletons of diagrams that no longer exist
    diagrams = all_diagrams()
    for diagram in diagrams:
        diagram.save()
    (SRC / "index.json").write_text(json.dumps([d.name for d in diagrams]))
    print(f"wrote {len(diagrams)} skeletons to {SRC}")


if __name__ == "__main__":
    generate()
