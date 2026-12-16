"""可视化标定工具。

用途：加载一张本地游戏截图，交互式完成三类标定——

1. 框选屏幕区域，保存「相对比例坐标」到 ``config/regions.json``
   （区域：手牌区、公共牌区、底池区、跟注区、在局人数区）；
2. 框选扑克牌角标，输入牌面代码（如 ``As``、``Kh``、``Td``），
   保存到 ``templates/cards/``；
3. 框选数字（0~9），输入对应数字，保存到 ``templates/digits/``，
   用于识别底池/跟注金额。

用法（在项目根目录下）：
    python tools/template_cropper.py [截图路径]

不传路径时弹出文件选择框。操作：

- 在画布上按住鼠标左键拖拽，框选目标区域；
- 「区域」下拉选择要标定的区域名，点「保存区域」暂存；
- 全部标定完后点「导出 regions.json」写入配置；
- 框选牌角标后点「保存牌面模板」，输入牌面代码即可存为 cards/<代码>.png；
- 框选数字后点「保存数字模板」，输入 0~9 即可存为 digits/<数字>.png。
"""

from __future__ import annotations

import json
import re
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

# 允许直接运行本文件：将项目根目录加入 sys.path
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image, ImageTk

from core.path_manager import CARDS_DIR, DIGITS_DIR, REGIONS_CONFIG, ensure_dir
from core.regions import REGION_KEYS, REGION_LABELS

# 牌面代码：点数(2-9/10/T/J/Q/K/A) + 花色(s/h/d/c)，大小写不敏感
_CARD_CODE_RE = re.compile(r"^([2-9]|10|[tjqka])([shdc])$", re.IGNORECASE)


def normalize_card_code(code: str) -> str | None:
    """规范化牌面代码：'as'/'AS' -> 'As'，'10h'/'TH' -> 'Th'；非法返回 None。"""
    m = _CARD_CODE_RE.match(code.strip())
    if not m:
        return None
    rank, suit = m.groups()
    rank = rank.upper().replace("10", "T")
    return f"{rank}{suit.lower()}"


class CalibrationApp:
    def __init__(self, root: tk.Tk, image_path: str):
        self.root = root
        root.title("DZ_PK_VINCE_DWAN 标定工具")

        self.image = Image.open(image_path).convert("RGB")
        self.img_w, self.img_h = self.image.size

        self.scale = 1.0
        self.regions: dict[str, dict] = {}
        self.sel: tuple[int, int, int, int] | None = None
        self._drag_start: tuple[int, int] | None = None
        self._rect_id: int | None = None
        self._label_to_key = {label: key for key, label in REGION_LABELS.items()}

        self._build_ui()
        self._load_image_into_canvas()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        toolbar = ttk.Frame(self.root, padding=6)
        toolbar.pack(side="top", fill="x")

        ttk.Button(toolbar, text="打开截图", command=self.open_image).pack(side="left")
        ttk.Label(toolbar, text="区域:").pack(side="left", padx=(14, 2))
        self.region_var = tk.StringVar(value=REGION_LABELS[REGION_KEYS[0]])
        ttk.Combobox(toolbar, textvariable=self.region_var,
                     values=list(REGION_LABELS.values()), state="readonly",
                     width=12).pack(side="left")
        ttk.Button(toolbar, text="保存区域", command=self.save_region).pack(side="left", padx=(8, 0))
        ttk.Button(toolbar, text="导出 regions.json", command=self.export_regions).pack(side="left", padx=(8, 0))
        ttk.Button(toolbar, text="保存牌面模板", command=self.save_card).pack(side="left", padx=(16, 0))
        ttk.Button(toolbar, text="保存数字模板", command=self.save_digit).pack(side="left", padx=(8, 0))
        ttk.Button(toolbar, text="清空选择", command=self.clear_selection).pack(side="left", padx=(8, 0))

        body = ttk.Frame(self.root)
        body.pack(side="top", fill="both", expand=True)

        self.canvas = tk.Canvas(body, bg="#222222", highlightthickness=0)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Escape>", lambda _e: self.clear_selection())

        side = ttk.Frame(body, width=300, padding=6)
        side.pack(side="right", fill="y")
        ttk.Label(side, text="已标定区域").pack(anchor="w")
        self.region_list = tk.Listbox(side, width=44)
        self.region_list.pack(fill="both", expand=True)
        self._refresh_region_list()

        self.status = tk.StringVar(value="就绪")
        ttk.Label(self.root, textvariable=self.status, anchor="w", padding=4).pack(
            side="bottom", fill="x")

    def _load_image_into_canvas(self) -> None:
        self.root.update_idletasks()
        cw = max(self.canvas.winfo_width(), 800)
        ch = max(self.canvas.winfo_height(), 600)
        self.scale = min(cw / self.img_w, ch / self.img_h, 1.0)
        disp = self.image.resize(
            (max(1, int(self.img_w * self.scale)), max(1, int(self.img_h * self.scale))),
            Image.Resampling.LANCZOS)
        self._photo = ImageTk.PhotoImage(disp)
        self.canvas.config(width=disp.width, height=disp.height)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, anchor="nw", image=self._photo)
        self._rect_id = None
        self.sel = None
        self.status.set(f"图像 {self.img_w}x{self.img_h}  缩放 {self.scale:.3f}  就绪")

    # ------------------------------------------------------------ 坐标映射
    def _canvas_to_image(self, cx: float, cy: float) -> tuple[int, int]:
        ix = int(cx / self.scale)
        iy = int(cy / self.scale)
        return min(max(ix, 0), self.img_w - 1), min(max(iy, 0), self.img_h - 1)

    # ------------------------------------------------------------ 鼠标事件
    def _on_press(self, event) -> None:
        self._drag_start = self._canvas_to_image(event.x, event.y)
        self.sel = None

    def _on_drag(self, event) -> None:
        if self._drag_start is None:
            return
        ix, iy = self._canvas_to_image(event.x, event.y)
        x0, y0 = self._drag_start
        self.sel = (min(x0, ix), min(y0, iy), max(x0, ix), max(y0, iy))
        self._draw_rect()

    def _on_release(self, event) -> None:
        if self._drag_start is None:
            return
        ix, iy = self._canvas_to_image(event.x, event.y)
        x0, y0 = self._drag_start
        x1, y1 = max(x0, ix), max(y0, iy)
        x0, y0 = min(x0, ix), min(y0, iy)
        self._drag_start = None
        if x1 - x0 < 2 or y1 - y0 < 2:  # 视为误点，忽略
            self.sel = None
            self._draw_rect()
            return
        self.sel = (x0, y0, x1, y1)
        self._draw_rect()

    def _draw_rect(self) -> None:
        if self._rect_id is not None:
            self.canvas.delete(self._rect_id)
            self._rect_id = None
        if self.sel is None:
            return
        x0, y0, x1, y1 = self.sel
        self._rect_id = self.canvas.create_rectangle(
            x0 * self.scale, y0 * self.scale, x1 * self.scale, y1 * self.scale,
            outline="#ff3b30", width=2)
        self.status.set(
            f"选框 相对 x={x0 / self.img_w:.4f} y={y0 / self.img_h:.4f} "
            f"w={(x1 - x0) / self.img_w:.4f} h={(y1 - y0) / self.img_h:.4f}")

    # ------------------------------------------------------------ 动作
    def _current_region_key(self) -> str:
        return self._label_to_key[self.region_var.get()]

    def save_region(self) -> None:
        if self.sel is None:
            messagebox.showwarning("提示", "请先在图像上拖拽框选一个区域。")
            return
        key = self._current_region_key()
        x0, y0, x1, y1 = self.sel
        self.regions[key] = {
            "x": round(x0 / self.img_w, 6),
            "y": round(y0 / self.img_h, 6),
            "w": round((x1 - x0) / self.img_w, 6),
            "h": round((y1 - y0) / self.img_h, 6),
        }
        self._refresh_region_list()
        self.status.set(f"已保存区域 {key}（{REGION_LABELS[key]}）")

    def export_regions(self) -> None:
        if not self.regions:
            messagebox.showwarning("提示", "尚未标定任何区域。")
            return
        data = {
            "_comment": "屏幕区域相对比例坐标（相对整张截图宽高，取值 0~1）。由 tools/template_cropper.py 生成。",
            "reference": {"width": self.img_w, "height": self.img_h},
            "regions": {k: self.regions[k] for k in REGION_KEYS if k in self.regions},
        }
        ensure_dir(REGIONS_CONFIG.parent)
        REGIONS_CONFIG.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        messagebox.showinfo("完成", f"已写入 {REGIONS_CONFIG}")

    def save_card(self) -> None:
        if self.sel is None:
            messagebox.showwarning("提示", "请先框选扑克牌角标。")
            return
        code = simpledialog.askstring("牌面代码", "输入牌面代码（如 As、Kh、Td）：")
        if not code:
            return
        norm = normalize_card_code(code)
        if norm is None:
            messagebox.showerror(
                "格式错误",
                f"无法识别牌面代码：{code}\n"
                "格式：点数(2-9/T/J/Q/K/A) + 花色(s/h/d/c)，如 As、Kh、Td。")
            return
        ensure_dir(CARDS_DIR)
        x0, y0, x1, y1 = self.sel
        crop = self.image.crop((x0, y0, x1, y1))
        out = CARDS_DIR / f"{norm}.png"
        if out.exists() and not messagebox.askyesno("覆盖", f"{norm}.png 已存在，是否覆盖？"):
            return
        crop.save(out)
        self.status.set(f"已保存牌面模板 {norm} -> {out}")

    def save_digit(self) -> None:
        if self.sel is None:
            messagebox.showwarning("提示", "请先框选一个数字。")
            return
        digit = simpledialog.askstring("数字模板", "输入数字（0-9，或 . 与 ,）：")
        if not digit:
            return
        digit = digit.strip()
        if len(digit) != 1 or digit not in "0123456789.,":
            messagebox.showerror("格式错误", f"只能输入单个数字（0-9）或小数点/逗号：{digit}")
            return
        ensure_dir(DIGITS_DIR)
        x0, y0, x1, y1 = self.sel
        crop = self.image.crop((x0, y0, x1, y1))
        out = DIGITS_DIR / f"{digit}.png"
        if out.exists() and not messagebox.askyesno("覆盖", f"{digit}.png 已存在，是否覆盖？"):
            return
        crop.save(out)
        self.status.set(f"已保存数字模板 {digit} -> {out}")

    def clear_selection(self) -> None:
        self.sel = None
        self._drag_start = None
        self._draw_rect()

    def open_image(self) -> None:
        path = filedialog.askopenfilename(
            title="选择游戏截图",
            filetypes=[("图片", "*.png *.jpg *.jpeg *.bmp"), ("所有文件", "*.*")])
        if not path:
            return
        self.image = Image.open(path).convert("RGB")
        self.img_w, self.img_h = self.image.size
        self._load_image_into_canvas()

    def _refresh_region_list(self) -> None:
        self.region_list.delete(0, "end")
        for key in REGION_KEYS:
            if key in self.regions:
                r = self.regions[key]
                self.region_list.insert(
                    "end", f"{REGION_LABELS[key]:<6} {key}: "
                           f"x={r['x']:.4f} y={r['y']:.4f} w={r['w']:.4f} h={r['h']:.4f}")
            else:
                self.region_list.insert("end", f"{REGION_LABELS[key]:<6} {key}: （未标定）")


def main() -> None:
    root = tk.Tk()
    root.geometry("1280x800")

    image_path = sys.argv[1] if len(sys.argv) > 1 else None
    if not image_path:
        image_path = filedialog.askopenfilename(
            title="选择游戏截图",
            filetypes=[("图片", "*.png *.jpg *.jpeg *.bmp"), ("所有文件", "*.*")])
    if not image_path:
        print("未选择截图，退出。")
        return
    if not Path(image_path).exists():
        print(f"截图不存在：{image_path}")
        return

    CalibrationApp(root, image_path)
    root.mainloop()


if __name__ == "__main__":
    main()
