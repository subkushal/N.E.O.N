import math
import queue
import tkinter as tk


STATE_COLORS = {
    "listening": ("#38bdf8", "#0284c7", "Listening..."),
    "followup": ("#22d3ee", "#0891b2", "Listening for follow-up..."),
    "thinking": ("#c084fc", "#7c3aed", "Thinking..."),
    "speaking": ("#34d399", "#059669", "Neon"),
}


class NeonOverlay:
    def __init__(self, on_click=None):
        self._queue = queue.Queue()
        self._visible = False
        self._phase = 0.0
        self._state = "listening"
        self._subtitle = "Listening..."
        self._on_click = on_click

        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.wm_attributes("-topmost", True)
        self.root.wm_attributes("-alpha", 0.94)

        # Transparent key color for true rounded corners on Windows
        self._bg_key = "#010101"
        self.root.configure(bg=self._bg_key)
        self.root.wm_attributes("-transparentcolor", self._bg_key)

        self.width = 300
        self.height = 74

        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        x = screen_w - self.width - 24
        y = screen_h - self.height - 68  # Sits cleanly above the Windows taskbar
        self.root.geometry(f"{self.width}x{self.height}+{x}+{y}")

        self.canvas = tk.Canvas(
            self.root,
            width=self.width,
            height=self.height,
            bg=self._bg_key,
            highlightthickness=0,
        )
        self.canvas.pack()
        if self._on_click is not None:
            self.canvas.bind("<Button-1>", lambda _event: self._on_click())

        self._draw_static_pill()
        self.root.withdraw()  # Hidden until activated

    def _draw_rounded_rect(self, x1, y1, x2, y2, r, **kwargs):
        points = [
            x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
            x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
            x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
        ]
        return self.canvas.create_polygon(points, smooth=True, **kwargs)

    def _draw_static_pill(self):
        # Dark glass pill body + subtle border
        self._draw_rounded_rect(
            2, 2, self.width - 2, self.height - 2, 34,
            fill="#0f172a", outline="#334155", width=2,
        )

        # Animated orb layers (left side of pill)
        cx, cy = 38, self.height // 2
        self._orb_outer = self.canvas.create_oval(
            cx - 22, cy - 22, cx + 22, cy + 22, fill="", outline="#38bdf8", width=2
        )
        self._orb_mid = self.canvas.create_oval(
            cx - 15, cy - 15, cx + 15, cy + 15, fill="#0284c7", outline=""
        )
        self._orb_core = self.canvas.create_oval(
            cx - 8, cy - 8, cx + 8, cy + 8, fill="#e0f2fe", outline=""
        )

        # Title & live status text
        self._title_id = self.canvas.create_text(
            74, 24, anchor="w", text="NEON",
            fill="#f8fafc", font=("Segoe UI", 10, "bold"),
        )
        self._sub_id = self.canvas.create_text(
            74, 47, anchor="w", text="Listening...",
            fill="#94a3b8", font=("Segoe UI", 9),
        )

    def _animate(self):
        if self._visible:
            self._phase += 0.22
            pulse = (math.sin(self._phase) + 1) / 2  # 0.0 -> 1.0
            cx, cy = 38, self.height // 2
            r_outer = 17 + pulse * 7
            r_mid = 11 + pulse * 4

            glow, core, _ = STATE_COLORS.get(self._state, STATE_COLORS["listening"])
            self.canvas.coords(self._orb_outer, cx - r_outer, cy - r_outer, cx + r_outer, cy + r_outer)
            self.canvas.coords(self._orb_mid, cx - r_mid, cy - r_mid, cx + r_mid, cy + r_mid)
            self.canvas.itemconfig(self._orb_outer, outline=glow)
            self.canvas.itemconfig(self._orb_mid, fill=core)

        self.root.after(40, self._animate)

    def _poll_queue(self):
        try:
            while True:
                action, state, text = self._queue.get_nowait()
                if action == "quit":
                    self.root.destroy()
                    return
                elif action == "hide":
                    self._visible = False
                    self.root.withdraw()
                elif action == "show":
                    self._state = state
                    default_label = STATE_COLORS.get(state, STATE_COLORS["listening"])[2]
                    display = (text or default_label).strip()
                    if len(display) > 32:
                        display = display[:29] + "..."
                    self.canvas.itemconfig(self._sub_id, text=display)
                    self._visible = True
                    self.root.deiconify()
                    self.root.lift()
        except queue.Empty:
            pass

        self.root.after(50, self._poll_queue)

    # Thread-safe public API
    def update_status(self, state: str, text: str = ""):
        if state == "idle":
            self._queue.put(("hide", "", ""))
        else:
            self._queue.put(("show", state, text))

    def close(self):
        self._queue.put(("quit", "", ""))

    def run(self):
        self._poll_queue()
        self._animate()
        self.root.mainloop()
