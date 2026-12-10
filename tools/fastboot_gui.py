#!/usr/bin/env python3
"""A7C fastboot 图形工具（Tkinter 单文件，无额外依赖）。

把 tools/a7c_fb.py 的 fastboot 命令和 tools/a3push.py 的载荷注入包成图形界面：

    简单使用 1 连接 RP2040（检测/编译/推送）→ 2 注入并等待 fastboot →
            3 darwin + 备份/恢复
    串口注入 串口选择（自动检测）+ 载荷构建 + a3push 发送
    设备    devices / info / getvar / storage / partition（可保存分区表）
    读取    dump（偏移、长度、切片、重试、续传）/ upload / armed
    写入    flash（单块）/ flash-part（整分区），双重确认
    诊断    darwin / peek / reboot / selftest

所有子进程都在仓库根目录（本文件上两级）执行，输出文件也限定在仓库内；
写入类命令沿用 a7c_fb.py 的双重闸门（仅 -Write 构建、设备端读回比对）。

用法：
    python tools\\fastboot_gui.py            # 打开 GUI
    python tools\\fastboot_gui.py --selftest # 只做离线自检，不碰相机

本文件只负责拼命令行和展示输出，不包含任何设备侧代码。
具体命令语义见 tools/README.md 的 §3（注入）与 §4（fastboot）。
"""

import importlib.util
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk
    _TK_ERROR = None
except Exception as exc:          # 无 tkinter 时仍允许 --selftest
    tk = None
    _TK_ERROR = exc

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
PY = sys.executable
CREATE_NO_WINDOW = 0x08000000 if sys.platform == 'win32' else 0

A3PUSH = TOOLS / 'a3push.py'
A7C_FB = TOOLS / 'a7c_fb.py'
HOST_CONTROL = TOOLS / 'host_control.py'
OUT_DIR = ROOT / 'out'
FW_DIR = ROOT / 'rp2040' / 'firmware'
FQBN = 'rp2040:rp2040:waveshare_rp2040_zero'
RP2040_VID = 0x2E8A
FASTBOOT_VID = 0x18D1
FASTBOOT_PID = 0x4EE0
FASTBOOT_WAIT = 180          # 换线后等待 fastboot 枚举的秒数
# 恢复目标由设备实时分区表解析；nflasha1/5 与分区表区不再硬禁，
# 但写入前 GUI 会强制风险确认（见 zone_danger / _confirm_danger）
# 三个分区下拉默认空，先读分区表（darwin / 刷新分区表）才有候选

# 进度行：flash-part 是 "piece 5/768 ..."，dump 是 "piece +0x... B OK 5/768"
RE_FLASH = re.compile(r'piece\s+(\d+)/(\d+)')
RE_DUMP = re.compile(r'piece\s+\+0x[0-9a-fA-F]+\s+\d+\s*B\s+OK\s+(\d+)/(\d+)')
RE_A3 = re.compile(r'\[a3\]\s+(\d+)/(\d+)\s*$')

# build.ps1 的构建模式：显示文本 -> (开关, 输出名)
BUILD_MODES = {
    '默认 payload': ('', 'payload'),
    '写入构建 -Write (payload_w)': ('-Write', 'payload_w'),
    '自检 -Selftest (selftest)': ('-Selftest', 'selftest'),
    '诊断 -Probe (probe)': ('-Probe', 'probe'),
    '诊断 -Probe2 (probe2)': ('-Probe2', 'probe2'),
    '诊断 -Probe3 (probe3)': ('-Probe3', 'probe3'),
    '诊断 -Enum (enum)': ('-Enum', 'enum'),
    '诊断 -Hold (hold)': ('-Hold', 'hold'),
    '诊断 -Trace (trace)': ('-Trace', 'trace'),
    '心跳 -Beat (beat)': ('-Beat', 'beat'),
    '心跳 -BeatT (beatt)': ('-BeatT', 'beatt'),
}

HELP_TEXT = """\
本工具只是 tools/a7c_fb.py 与 tools/a3push.py 的图形前端，命令语义以
tools/README.md 为准。要点：

· 路径：-o / -f / upload 的输出都必须在仓库目录内（默认 out\\）。
· dump：每次 arm + upload 一片，默认切片 16384 B（硬件上更长会断）；
  断线会自动重试，--resume 从已有文件末尾继续。
· flash：flash / flash-part 只有 build.ps1 -Write 构建的载荷才带写命令；
  目标 `nflasha<N>` 由设备按实时分区表解析。nflasha1（系统组/升级）、
  nflasha5（热启动）以及覆盖 LBA 0..127 分区表区的写入都不禁止——救砖
  时往往正需要动它们——但会先弹出风险说明，并要求手打分区名确认。
  设备端每片写完会读回逐字节比对，OKAY 才代表内容一致。
· 风险自担：写坏 nflasha1/5 或分区表区后，fastboot 自身会失去定位和
  恢复能力，可能只剩 service mode / JIRITSU 或外部编程器能救回。
· 简单使用（第一个标签页）：按 1→2→3 走一遍完整流程。1 连接 RP2040：
  检测端口/PID + ping、编译固件、推送固件；2 注入：选载荷与方式（默认
  冷启动），发送后按提示把相机 USB 线改为直连电脑，自动等待 18d1:4ee0；
  3 fastboot：枚举后自动执行一次 darwin 并读取分区表，然后由你控制
  单个/全部分区备份（dump）与恢复（flash-part）。备份/恢复/批量三个分区
  下拉默认是空的，读表成功后才有候选；darwin 失败也会继续读表，另有
  「刷新分区表」按钮。
· 批量恢复（单独标签页）：扫描目录或多选 .bin，文件名 nflasha10.bin 会
  自动匹配分区，其余手动指定；启动前列出完整计划确认一次，然后按顺序
  逐个 flash-part，任一项失败即停止，其余不动。含 nflasha1/5 时计划里标
  [高风险]，需再手打 DANGER 确认。
· 界面：每个标签页内容都可垂直滚动（滚轮/右侧滚动条），窗口拉小也能看全；
  底部日志框固定 10 行，滚轮在日志内优先滚动日志。
· 串口注入（手动）：串口下拉默认「自动检测」，也可手动选择；插好桥接板
  后点「刷新」。下方的「构建载荷」直接调 payload\build.ps1，-Write 输出
  out\payload_w.a3，成功后自动填入镜像栏；「先清理 -Clean」会删除整个
  out\（含备份），执行前会再确认。
· a3push 默认只打印记录计划，加 --send 才发送；冷启动要求相机先
  断电、桥接板接好，发送后在等待窗口内装电池开机。
· selftest：a7c_fb.py selftest 不需要设备，可用来确认工具本身正常。

救砖示例（本仓库已知场景）：注入 out\\payload_w.a3 → info → dump 备份 →
flash-part nflasha10 -f out\\nflasha10.bin → 再 dump 比对 SHA-256。
"""


def repo_rel(value, must_exist=False):
    """把用户输入变成仓库内路径；返回 (绝对 Path, 相对仓库的 posix 字符串)。"""
    p = Path(value.strip())
    if not p.is_absolute():
        p = ROOT / p
    p = p.resolve()
    try:
        rel = p.relative_to(ROOT)
    except ValueError:
        raise ValueError('路径必须在仓库目录内：\n%s' % ROOT)
    if must_exist and not p.exists():
        raise ValueError('文件不存在：\n%s' % p)
    return p, rel.as_posix()


def guess_payload():
    for name in ('payload_w.a3', 'payload.a3'):
        p = OUT_DIR / name
        if p.exists():
            return str(p)
    return ''


def arduino_cli():
    found = shutil.which('arduino-cli')
    if found:
        return found
    cand = Path(r'C:\Program Files\Arduino CLI\arduino-cli.exe')
    return str(cand) if cand.exists() else ''


def find_pioasm():
    bases = [os.environ.get('LOCALAPPDATA'), Path.home() / 'AppData' / 'Local',
             Path.home() / '.arduino15']
    for base in bases:
        if not base:
            continue
        root = Path(base) / 'Arduino15' / 'packages' / 'rp2040' / 'tools'
        hits = sorted(root.glob('pqt-pioasm/*/pioasm.exe'))
        if hits:
            return str(hits[0])
    return ''


def rp2040_port():
    """枚举串口，返回 RP2040 CDC 的 COM 口（无则空串）。"""
    try:
        from serial.tools import list_ports
        ports = list(list_ports.comports())
    except Exception:
        return ''
    for p in ports:
        if p.vid == RP2040_VID:
            return p.device
    for p in ports:
        desc = (p.description or '') + ' ' + (getattr(p, 'product', '') or '')
        if 'RP2040' in desc or 'Pico' in desc:
            return p.device
    return ''


def fastboot_present():
    try:
        import usb.core
        return usb.core.find(idVendor=FASTBOOT_VID,
                             idProduct=FASTBOOT_PID) is not None
    except Exception:
        return False


def human_size(n):
    if n >= 1 << 20:
        return '%.1f MiB' % (n / float(1 << 20))
    if n >= 1 << 10:
        return '%.1f KiB' % (n / float(1 << 10))
    return '%d B' % n


def zone_valid(zone):
    """分区名是否合法：nflasha<N> 或 nflasha<N>_s0，N >= 1。"""
    m = re.fullmatch(r'nflasha(\d+)(_s0)?', (zone or '').strip())
    return bool(m) and int(m.group(1)) >= 1


def zone_danger(zone):
    """高风险目标：nflasha1（系统组/升级）、nflasha5（热启动）。

    不禁止写入，由调用方在动手前强制确认。写坏这两处的后果不是数据丢失，
    而是 fastboot 自身失去定位/恢复能力。
    """
    m = re.fullmatch(r'nflasha(\d+)(_s0)?', (zone or '').strip())
    return bool(m) and int(m.group(1)) in (1, 5)


DANGER_NOTE = (
    '以下目标属于高风险：\n'
    '  · nflasha1（System Group / Updater）：系统组与升级镜像写坏后，\n'
    '    设备无法走官方升级路径修复；\n'
    '  · nflasha5（Warm Boot）：热启动镜像写坏后，异常恢复/升级可能反复失败；\n'
    '  · 覆盖 LBA 0..127 的分区（SDM2 分区表区）：载荷靠这张表定位所有\n'
    '    分区，写坏后 dump / flash-part 全部失效，只能靠 service mode 或\n'
    '    外部编程器救回。\n'
    '\n这不是"数据敏感"而是"修复能力敏感"：一旦写坏，fastboot 自己就失去\n'
    '定位和恢复能力，可修的砖会变成不可修的砖。'
)


class FastbootGUI:
    def __init__(self, root):
        self.root = root
        self.proc = None
        self.q = None
        self.on_done = None
        self.captured = []
        self.last_output = ''
        self.buttons = []
        self._port_map = {}
        self._port_boxes = []
        self._scroll_canvases = {}
        self._zone_size = {}
        self.zone_rows = []
        self._wait_active = False
        self._wait_deadline = 0.0
        self._fastboot_ready = False
        self._build()
        self._poll()
        self._log('A7C fastboot 工具就绪。先「设备 → 检测设备」，'
                  '注入见「串口注入」页。\n', 'cmd')

    # ---- 通用控件 ---------------------------------------------------------
    def _btn(self, parent, text, cmd, width=None):
        b = ttk.Button(parent, text=text, command=cmd)
        if width:
            b.configure(width=width)
        self.buttons.append(b)
        return b

    def _row(self, parent, row, label, var, width=28, browse=None,
             browse_text='浏览…'):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky='w',
                                          padx=6, pady=3)
        e = ttk.Entry(parent, textvariable=var, width=width)
        e.grid(row=row, column=1, sticky='we', padx=4, pady=3)
        if browse:
            self._btn(parent, browse_text, browse, 8).grid(
                row=row, column=2, padx=6, pady=3)
        return e

    def _hint(self, parent, row, text, colspan=3):
        ttk.Label(parent, text=text, foreground='#888', wraplength=860,
                  justify='left').grid(row=row, column=0, columnspan=colspan,
                                       sticky='w', padx=6, pady=(0, 4))

    def _scroll_tab(self, nb, text):
        """标签页内容放进带垂直滚动的画布，窗口小也能看全。"""
        outer = ttk.Frame(nb)
        nb.add(outer, text=text)
        canvas = tk.Canvas(outer, highlightthickness=0, borderwidth=0)
        vsb = ttk.Scrollbar(outer, orient='vertical', command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side='right', fill='y')
        canvas.pack(side='left', fill='both', expand=True)
        inner = ttk.Frame(canvas)
        win = canvas.create_window((0, 0), window=inner, anchor='nw')
        inner.bind('<Configure>', lambda e: canvas.configure(
            scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>',
                    lambda e: canvas.itemconfigure(win, width=e.width))
        self._scroll_canvases[canvas] = canvas
        return inner

    def _on_wheel(self, event):
        """滚轮只滚动指针所在标签页的画布；Text/Treeview 自己处理滚轮。"""
        try:
            w = self.root.winfo_containing(event.x_root, event.y_root)
        except (tk.TclError, KeyError):
            # ttk.Combobox 弹出的候选列表是 Tcl 侧的 toplevel（*.popdown），
            # 不在 Python 的 widget 树里，winfo_containing 会抛 KeyError。
            return
        while w is not None:
            canvas = self._scroll_canvases.get(w)
            if canvas is not None:
                canvas.yview_scroll(-1 if event.delta > 0 else 1, 'units')
                return
            w = w.master

    def _confirm_danger(self, zones, token=None):
        """高风险分区不禁止写入，但要求先看风险说明、再手打确认。"""
        bad = [z for z in zones if zone_danger(z)]
        if not bad:
            return True
        if not messagebox.askyesno(
                '高风险分区', '%s\n\n目标：%s\n\n仍然继续？'
                % (DANGER_NOTE, ', '.join(bad)),
                icon='warning', parent=self.root):
            return False
        token = token or bad[0]
        typed = simpledialog.askstring(
            '高风险分区',
            '输入 %s 确认写入 %s：' % (token, ', '.join(bad)),
            parent=self.root)
        return (typed or '').strip() == token

    # ---- 界面 -------------------------------------------------------------
    def _build(self):
        self.root.title('A7C fastboot 工具')
        self.root.geometry('1024x780')
        self.root.minsize(720, 520)

        bottom = ttk.Frame(self.root)
        bottom.pack(side='bottom', fill='x', padx=8, pady=(0, 6))

        prow = ttk.Frame(bottom)
        prow.pack(fill='x')
        self.pb = ttk.Progressbar(prow, mode='determinate', maximum=100)
        self.pb.pack(fill='x')
        self.plabel = ttk.Label(prow, text='进度: -', foreground='#555')
        self.plabel.pack(anchor='w')

        toolbar = ttk.Frame(bottom)
        toolbar.pack(fill='x')
        self.status_var = tk.StringVar(value='空闲')
        ttk.Label(toolbar, textvariable=self.status_var,
                  foreground='#555').pack(side='left')
        self.btn_stop = self._btn(toolbar, '停止', self.do_stop, 8)
        self.btn_stop.state(['disabled'])
        self.btn_stop.pack(side='right')
        self._btn(toolbar, '清空日志', self._clear_log, 9).pack(
            side='right', padx=4)

        self.log_text = tk.Text(
            bottom, height=10, wrap='word', font=('Consolas', 9),
            bg='#12161c', fg='#d6dee8', insertbackground='#d6dee8',
            relief='flat', padx=6, pady=4)
        sb = ttk.Scrollbar(bottom, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        self.log_text.pack(fill='x', padx=(0, 0), pady=(4, 0))
        self.log_text.tag_configure('err', foreground='#ff7b7b')
        self.log_text.tag_configure('ok', foreground='#7bd88f')
        self.log_text.tag_configure('warn', foreground='#ffd166')
        self.log_text.tag_configure('cmd', foreground='#6cc4ff')
        self.log_text.configure(state='disabled')

        nb = ttk.Notebook(self.root)
        nb.pack(fill='both', expand=True, padx=8, pady=6)
        self.root.bind_all('<MouseWheel>', self._on_wheel, add='+')
        self.port_var = tk.StringVar(value='自动检测')
        self._build_simple_tab(nb)
        self._build_inject_tab(nb)
        self._build_device_tab(nb)
        self._build_dump_tab(nb)
        self._build_flash_tab(nb)
        self._build_batch_tab(nb)
        self._build_diag_tab(nb)
        self._build_help_tab(nb)
        self.refresh_ports()

    def _build_device_tab(self, nb):
        tab = self._scroll_tab(nb, '设备')
        tab.columnconfigure(1, weight=1)

        bar = ttk.Frame(tab)
        bar.grid(row=0, column=0, columnspan=3, sticky='we', pady=(6, 2))
        for text, cmd in (('检测设备', self.do_devices),
                          ('设备信息 info', self.do_info),
                          ('分区表 partition', self.do_partition),
                          ('分区表 → 文件', self.do_partition_save),
                          ('存储标识 storage', self.do_storage)):
            self._btn(bar, text, cmd, 16).pack(side='left', padx=3)

        self.getvar_var = tk.StringVar(value='product')
        self._row(tab, 1, 'getvar 变量', self.getvar_var, width=24)
        self._btn(tab, '读取', self.do_getvar, 10).grid(
            row=1, column=2, padx=6, sticky='w')

        self._hint(tab, 2,
                   'devices 只列举 18d1:4ee0 不打开设备；info 读 version / '
                   'product / serialno / max-download-size；partition 读 SDM2 '
                   '分区表，可另存为 out\\parts.txt。')

    def _build_dump_tab(self, nb):
        tab = self._scroll_tab(nb, '读取')
        tab.columnconfigure(1, weight=1)

        self.dump_zone = tk.StringVar()
        self.dump_off = tk.StringVar(value='0')
        self.dump_len = tk.StringVar()
        self.dump_slice = tk.StringVar(value='16384')
        self.dump_retries = tk.StringVar(value='3')
        self.dump_resume = tk.BooleanVar(value=False)
        self.dump_single = tk.BooleanVar(value=False)
        self.dump_out = tk.StringVar(value='out\\dump.bin')

        self._row(tab, 0, '分区名', self.dump_zone)
        self._row(tab, 1, '偏移（字节）', self.dump_off, width=16)
        self._row(tab, 2, '长度（字节，空=到末尾）', self.dump_len, width=16)
        self._row(tab, 3, '切片 --slice', self.dump_slice, width=16)
        self._row(tab, 4, '重试 --retries', self.dump_retries, width=16)
        self._row(tab, 5, '输出文件', self.dump_out, browse=self._pick_dump_out,
                  browse_text='另存…')

        opts = ttk.Frame(tab)
        opts.grid(row=6, column=0, columnspan=3, sticky='w', padx=6)
        ttk.Checkbutton(opts, text='续传 --resume',
                        variable=self.dump_resume).pack(side='left', padx=(0, 12))
        ttk.Checkbutton(opts, text='单次 --single',
                        variable=self.dump_single).pack(side='left')

        bar = ttk.Frame(tab)
        bar.grid(row=7, column=0, columnspan=3, sticky='w', pady=6)
        self._btn(bar, '导出 dump', self.do_dump, 14).pack(side='left', padx=3)
        self._btn(bar, '查询 armed', self.do_armed, 12).pack(side='left', padx=3)

        self.upload_out = tk.StringVar(value='out\\upload.bin')
        self._row(tab, 8, 'upload 输出', self.upload_out,
                  browse=self._pick_upload_out, browse_text='另存…')
        self._btn(tab, '导出已就绪数据 upload', self.do_upload, 22).grid(
            row=8, column=2, padx=6, sticky='w')

        self._hint(tab, 9,
                   'dump 按 arm + upload 逐片导出，切片必须是 512 的倍数且 '
                   '≤ 16384。断线会自动重试；--resume 从已有文件末尾继续。'
                   '文件必须落在仓库目录内（默认 out\\）。')

    def _build_flash_tab(self, nb):
        tab = self._scroll_tab(nb, '写入')
        tab.columnconfigure(1, weight=1)

        self.flash_zone = tk.StringVar()
        self.flash_file = tk.StringVar()
        self.flash_confirm = tk.BooleanVar(value=False)

        self._row(tab, 0, '分区名 zone', self.flash_zone)
        self._row(tab, 1, '源文件', self.flash_file,
                  browse=self._pick_flash_file, browse_text='浏览…')
        ttk.Checkbutton(
            tab, text='我已确认：向相机 flash 写入（nflasha1/5 属高风险，'
                      '会再要求手动确认）',
            variable=self.flash_confirm).grid(row=2, column=0, columnspan=3,
                                              sticky='w', padx=6, pady=4)

        bar = ttk.Frame(tab)
        bar.grid(row=3, column=0, columnspan=3, sticky='w', pady=6)
        self._btn(bar, 'flash 单块写入', self.do_flash, 18).pack(
            side='left', padx=3)
        self._btn(bar, 'flash-part 整分区', self.do_flashpart, 20).pack(
            side='left', padx=3)

        self._hint(tab, 4,
                   '写入只对 build.ps1 -Write 构建的载荷可用；目标范围由设备'
                   '按实时分区表解析。nflasha1 / nflasha5 与分区表区不禁止，'
                   '但会先弹出风险说明、要你手打分区名确认。'
                   'flash 要求文件 ≤ 16 KiB；flash-part 按 16 KiB 分块，'
                   '长度必须是 512 的倍数且不超过该分区。设备端写完会读回比对。')

    def _build_batch_tab(self, nb):
        tab = self._scroll_tab(nb, '批量恢复')
        tab.columnconfigure(1, weight=1)

        self.batch_dir = tk.StringVar(value=str(OUT_DIR))
        ttk.Label(tab, text='文件目录').grid(row=0, column=0, sticky='w',
                                            padx=6, pady=3)
        ttk.Entry(tab, textvariable=self.batch_dir).grid(
            row=0, column=1, sticky='we', padx=4, pady=3)
        bar = ttk.Frame(tab)
        bar.grid(row=0, column=2, sticky='w', padx=6)
        self._btn(bar, '选择…', self._pick_batch_dir, 7).pack(side='left')
        self._btn(bar, '扫描目录', self.do_batch_scan, 9).pack(
            side='left', padx=3)
        self._btn(bar, '添加文件…', self.do_batch_add, 10).pack(
            side='left', padx=3)

        cols = ('file', 'zone', 'size', 'state')
        self.batch_tree = ttk.Treeview(tab, columns=cols, show='headings',
                                       height=10)
        for c, text, w in (('file', '文件', 420), ('zone', '分区', 120),
                           ('size', '大小', 100), ('state', '状态', 240)):
            self.batch_tree.heading(c, text=text)
            self.batch_tree.column(c, width=w, anchor='w',
                                   stretch=(c == 'file'))
        self.batch_tree.grid(row=1, column=0, columnspan=3, sticky='we',
                             padx=6, pady=4)
        tab.rowconfigure(1, weight=1)
        sb = ttk.Scrollbar(tab, command=self.batch_tree.yview)
        sb.grid(row=1, column=3, sticky='ns')
        self.batch_tree.configure(yscrollcommand=sb.set)

        r = ttk.Frame(tab)
        r.grid(row=2, column=0, columnspan=4, sticky='w', padx=6, pady=2)
        ttk.Label(r, text='选中行改成').pack(side='left')
        self.batch_zone = tk.StringVar()
        self.batch_zone_box = ttk.Combobox(
            r, textvariable=self.batch_zone, state='readonly', width=16,
            values=())
        self.batch_zone_box.pack(side='left', padx=6)
        self._btn(r, '应用到选中', self.do_batch_set_zone, 11).pack(
            side='left', padx=3)
        self._btn(r, '移除选中', self.do_batch_remove, 9).pack(
            side='left', padx=3)
        self._btn(r, '清空', self.do_batch_clear, 7).pack(side='left', padx=3)

        r = ttk.Frame(tab)
        r.grid(row=3, column=0, columnspan=4, sticky='w', padx=6, pady=4)
        self._btn(r, '启动批量恢复', self.do_batch_start, 14).pack(
            side='left', padx=3)
        self._btn(r, '刷新分区表', self._refresh_zones, 12).pack(
            side='left', padx=3)
        self.batch_state = tk.StringVar(value='空')
        ttk.Label(r, textvariable=self.batch_state,
                  foreground='#555').pack(side='left', padx=8)

        self._hint(tab, 4,
                   '「扫描目录」加入目录里所有 .bin；文件名形如 '
                   'nflasha10.bin 会自动匹配分区，其余请在下方选分区后'
                   '「应用到选中」。启动前会列出完整计划确认一次，然后按列表'
                   '顺序逐个 flash-part；任一项失败即停止，其余不动。'
                   'nflasha1/5 也可选，但计划里会标 [高风险]，并要求手打 '
                   'DANGER 再确认。',
                   colspan=4)

        self._batch_items = {}
        self._batch_seq = 0
        self._batch_queue = []
        self._batch_total = 0
        self._batch_fail = []

    def _build_diag_tab(self, nb):
        tab = self._scroll_tab(nb, '诊断')
        tab.columnconfigure(1, weight=1)

        self.darwin_args = tk.StringVar()
        self._row(tab, 0, 'darwin 参数', self.darwin_args)
        self._btn(tab, '执行 darwin', self.do_darwin, 14).grid(
            row=0, column=2, padx=6, sticky='w')

        self.peek_var = tk.StringVar()
        self._row(tab, 1, 'peek 地址', self.peek_var)
        self._btn(tab, '读取', self.do_peek, 10).grid(
            row=1, column=2, padx=6, sticky='w')

        bar = ttk.Frame(tab)
        bar.grid(row=2, column=0, columnspan=3, sticky='w', pady=6)
        self._btn(bar, 'reboot', self.do_reboot, 12).pack(side='left', padx=3)
        self._btn(bar, 'selftest（无需设备）', self.do_selftest, 20).pack(
            side='left', padx=3)

        self._hint(tab, 3,
                   'darwin 是只读 SIO 交换，用作载荷存活/复位观测点。'
                   'peek 支持多个 addr[:len]，空格分隔，均按十六进制解析。'
                   'reboot 只让载荷回 OKAY 后断开 D+，不会写 flash。')

    def _build_simple_tab(self, nb):
        tab = self._scroll_tab(nb, '简单使用')

        # 1. RP2040
        f1 = ttk.LabelFrame(tab, text='1 · 连接 RP2040 桥接板')
        f1.pack(fill='x', padx=4, pady=(6, 4))
        r = ttk.Frame(f1)
        r.pack(fill='x', padx=6, pady=3)
        ttk.Label(r, text='串口').pack(side='left')
        self.simple_port_box = ttk.Combobox(
            r, textvariable=self.port_var, state='readonly', width=30)
        self.simple_port_box.pack(side='left', padx=6)
        self._port_boxes.append(self.simple_port_box)
        self._btn(r, '刷新', self.refresh_ports, 8).pack(side='left', padx=3)
        self._btn(r, '检测（端口/PID + ping）', self.do_simple_detect,
                  22).pack(side='left', padx=3)

        r = ttk.Frame(f1)
        r.pack(fill='x', padx=6, pady=3)
        self._btn(r, '编译固件', self.do_simple_build_fw, 12).pack(
            side='left', padx=3)
        self._btn(r, '推送固件', self.do_simple_flash_fw, 12).pack(
            side='left', padx=3)
        self.simple_fw_state = tk.StringVar(value='未检测')
        ttk.Label(r, textvariable=self.simple_fw_state,
                  foreground='#555').pack(side='left', padx=8)
        ttk.Label(f1, text='固件只需烧写一次；编译需要 arduino-cli 与 rp2040 核心。',
                  foreground='#888').pack(anchor='w', padx=8, pady=(0, 4))

        # 2. 注入
        f2 = ttk.LabelFrame(tab, text='2 · 注入载荷')
        f2.pack(fill='x', padx=4, pady=4)
        r = ttk.Frame(f2)
        r.pack(fill='x', padx=6, pady=3)
        ttk.Label(r, text='载荷 .a3').pack(side='left')
        self.simple_payload = tk.StringVar(value=guess_payload())
        ttk.Entry(r, textvariable=self.simple_payload).pack(
            side='left', fill='x', expand=True, padx=6)
        self._btn(r, '浏览…', self._pick_simple_payload, 8).pack(side='left')

        r = ttk.Frame(f2)
        r.pack(fill='x', padx=6, pady=3)
        ttk.Label(r, text='注入方式').pack(side='left')
        self.simple_mode = tk.StringVar(value='冷启动（默认）')
        ttk.Combobox(r, textvariable=self.simple_mode, state='readonly',
                     width=16, values=('冷启动（默认）', '默认', '流式（秒）')
                     ).pack(side='left', padx=6)
        self.simple_stream = tk.StringVar(value='60')
        ttk.Entry(r, textvariable=self.simple_stream, width=6).pack(
            side='left')
        ttk.Label(r, text='秒').pack(side='left', padx=(2, 10))
        self._btn(r, '开始注入', self.do_simple_inject, 12).pack(
            side='left', padx=3)
        self._btn(r, '等待 fastboot 设备', self.start_wait_fastboot, 20).pack(
            side='left', padx=3)

        r = ttk.Frame(f2)
        r.pack(fill='x', padx=6, pady=(0, 4))
        self.simple_inject_state = tk.StringVar(value='未注入')
        ttk.Label(r, textvariable=self.simple_inject_state,
                  foreground='#555').pack(side='left')
        ttk.Label(f2, text='冷启动：点「开始注入」后给相机装上电池并开机；'
                           '发送完成后按提示把相机 USB 线改为直连电脑。',
                  foreground='#888').pack(anchor='w', padx=8, pady=(0, 4))

        # 3. fastboot
        f3 = ttk.LabelFrame(tab, text='3 · fastboot（枚举后自动执行一次 darwin）')
        f3.pack(fill='x', padx=4, pady=4)
        r = ttk.Frame(f3)
        r.pack(fill='x', padx=6, pady=3)
        self._btn(r, '重新执行 darwin', self.do_simple_darwin, 16).pack(
            side='left', padx=3)
        self._btn(r, '刷新分区表', self._refresh_zones, 12).pack(
            side='left', padx=3)
        self.simple_fb_state = tk.StringVar(value='等待 fastboot 设备')
        ttk.Label(r, textvariable=self.simple_fb_state,
                  foreground='#555').pack(side='left', padx=8)

        r = ttk.Frame(f3)
        r.pack(fill='x', padx=6, pady=3)
        ttk.Label(r, text='备份分区').pack(side='left')
        self.simple_zone = tk.StringVar()
        self.simple_zone_box = ttk.Combobox(
            r, textvariable=self.simple_zone, width=16, values=())
        self.simple_zone_box.pack(side='left', padx=6)
        self.simple_zone_box.bind('<<ComboboxSelected>>',
                                  self._on_simple_zone)
        ttk.Label(r, text='输出').pack(side='left')
        self.simple_backup_out = tk.StringVar()
        ttk.Entry(r, textvariable=self.simple_backup_out).pack(
            side='left', fill='x', expand=True, padx=6)
        self._btn(r, '另存…', self._pick_simple_backup, 8).pack(side='left')
        self._btn(r, '备份', self.do_simple_backup, 10).pack(
            side='left', padx=6)

        r = ttk.Frame(f3)
        r.pack(fill='x', padx=6, pady=3)
        self._btn(r, '备份全部分区（到目录）', self.do_simple_backup_all,
                  20).pack(side='left', padx=3)
        self.simple_backup_all_state = tk.StringVar(value='')
        ttk.Label(r, textvariable=self.simple_backup_all_state,
                  foreground='#555').pack(side='left', padx=8)

        r = ttk.Frame(f3)
        r.pack(fill='x', padx=6, pady=3)
        ttk.Label(r, text='恢复分区').pack(side='left')
        self.simple_restore_zone = tk.StringVar()
        self.simple_restore_box = ttk.Combobox(
            r, textvariable=self.simple_restore_zone, state='readonly',
            width=16, values=())
        self.simple_restore_box.pack(side='left', padx=6)
        ttk.Label(r, text='文件').pack(side='left')
        self.simple_restore_file = tk.StringVar()
        ttk.Entry(r, textvariable=self.simple_restore_file).pack(
            side='left', fill='x', expand=True, padx=6)
        self._btn(r, '浏览…', self._pick_simple_restore, 8).pack(side='left')
        self._btn(r, '恢复', self.do_simple_restore, 10).pack(
            side='left', padx=6)

        ttk.Label(f3, text='备份使用 dump（只读），可单个或全部分区；'
                           '恢复使用 flash-part，分区名由设备实时分区表解析。'
                           'nflasha1（系统组）/ nflasha5（热启动）不禁止写入，'
                           '但会先显示风险说明并要求手打分区名确认。'
                           '设备端逐块读回比对。',
                  foreground='#888').pack(anchor='w', padx=8, pady=(0, 4))

    def _build_inject_tab(self, nb):
        tab = self._scroll_tab(nb, '串口注入')
        tab.columnconfigure(1, weight=1)

        self.a3_image = tk.StringVar(value=guess_payload())
        self.a3_expect = tk.StringVar(value='18d1:4ee0')
        self.a3_mode = tk.StringVar(value='cold')
        self.a3_stream = tk.StringVar(value='60')
        self.a3_probe = tk.BooleanVar(value=False)
        self.a3_entry = tk.BooleanVar(value=False)

        self.a3_image_entry = self._row(tab, 0, '镜像 .a3', self.a3_image,
                                       browse=self._pick_a3, browse_text='浏览…')

        ttk.Label(tab, text='串口').grid(row=1, column=0, sticky='w',
                                        padx=6, pady=3)
        self.port_box = ttk.Combobox(tab, textvariable=self.port_var,
                                     state='readonly', width=34)
        self.port_box.grid(row=1, column=1, sticky='we', padx=4, pady=3)
        self._port_boxes.append(self.port_box)
        self._btn(tab, '刷新', self.refresh_ports, 8).grid(
            row=1, column=2, padx=6, pady=3)

        self._row(tab, 2, '期望 VID:PID', self.a3_expect, width=16)

        mode = ttk.LabelFrame(tab, text='发送方式')
        mode.grid(row=3, column=0, columnspan=3, sticky='we', padx=6, pady=4)
        ttk.Radiobutton(mode, text='默认（复位后单次）',
                        variable=self.a3_mode, value='default').pack(
            side='left', padx=6)
        ttk.Radiobutton(mode, text='冷启动 --cold',
                        variable=self.a3_mode, value='cold').pack(
            side='left', padx=6)
        ttk.Radiobutton(mode, text='流式 --stream',
                        variable=self.a3_mode, value='stream').pack(
            side='left', padx=6)
        self.a3_stream_entry = ttk.Entry(mode, textvariable=self.a3_stream,
                                         width=6)
        self.a3_stream_entry.pack(side='left', padx=2)
        ttk.Label(mode, text='秒').pack(side='left')

        probebar = ttk.Frame(tab)
        probebar.grid(row=4, column=0, columnspan=3, sticky='w', padx=6)
        ttk.Checkbutton(probebar, text='--probe（只读链路诊断）',
                        variable=self.a3_probe,
                        command=self._sync_inject).pack(side='left', padx=(0, 12))
        ttk.Checkbutton(probebar, text='--entry-test（组闭合诊断）',
                        variable=self.a3_entry,
                        command=self._sync_inject).pack(side='left')

        bar = ttk.Frame(tab)
        bar.grid(row=5, column=0, columnspan=3, sticky='w', pady=6)
        self._btn(bar, '发送（--send）', self.do_inject_send, 18).pack(
            side='left', padx=3)
        self._btn(bar, '只看计划', self.do_inject_plan, 14).pack(
            side='left', padx=3)

        build = ttk.LabelFrame(tab, text='构建载荷 payload\\build.ps1')
        build.grid(row=6, column=0, columnspan=3, sticky='we', padx=6, pady=4)
        self.build_mode = tk.StringVar(value='写入构建 -Write (payload_w)')
        self.build_clean = tk.BooleanVar(value=False)
        ttk.Combobox(build, textvariable=self.build_mode, state='readonly',
                     values=list(BUILD_MODES), width=32).pack(
            side='left', padx=6, pady=6)
        ttk.Checkbutton(build, text='先清理 -Clean（会删除整个 out\\）',
                        variable=self.build_clean).pack(side='left', padx=6)
        self._btn(build, '构建', self.do_build, 10).pack(side='left', padx=6)

        self._hint(tab, 7,
                   '发送前相机必须断电、RP2040 桥接板接好。串口默认自动检测，'
                   '可手动选择。冷启动：点按钮后在等待窗口内装上电池并开机。'
                   'probe / entry-test 不使用镜像。默认只打印记录计划，不发送。'
                   '构建成功后会自动把输出 .a3 填入上面的镜像栏。')

    def _build_help_tab(self, nb):
        tab = ttk.Frame(nb)
        nb.add(tab, text='说明')
        txt = tk.Text(tab, wrap='word', font=('Consolas', 9), bg='#fbfbf7',
                      fg='#222', relief='flat', padx=10, pady=8)
        sb = ttk.Scrollbar(tab, command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        txt.pack(fill='both', expand=True)
        txt.insert('1.0', HELP_TEXT)
        txt.configure(state='disabled')

    # ---- 文件选择 ---------------------------------------------------------
    def _ask_open(self, var, title, pattern='*.bin'):
        p = filedialog.askopenfilename(
            parent=self.root, title=title, initialdir=str(OUT_DIR),
            filetypes=[(pattern, pattern), ('所有文件', '*.*')])
        if p:
            var.set(p)

    def _ask_save(self, var, title, default):
        p = filedialog.asksaveasfilename(
            parent=self.root, title=title, initialdir=str(OUT_DIR),
            initialfile=default, defaultextension='.bin',
            filetypes=[('文件', '*.bin'), ('所有文件', '*.*')])
        if p:
            var.set(p)

    def _pick_dump_out(self):
        self._ask_save(self.dump_out, 'dump 输出文件', 'dump.bin')

    def _pick_upload_out(self):
        self._ask_save(self.upload_out, 'upload 输出文件', 'upload.bin')

    def _pick_flash_file(self):
        self._ask_open(self.flash_file, '选择要写入的镜像')

    def _pick_a3(self):
        p = filedialog.askopenfilename(
            parent=self.root, title='选择 .a3 载荷', initialdir=str(OUT_DIR),
            filetypes=[('A3 载荷', '*.a3'), ('所有文件', '*.*')])
        if p:
            self.a3_image.set(p)

    def _sync_inject(self):
        diag = self.a3_probe.get() or self.a3_entry.get()
        state = ['disabled'] if diag else ['!disabled']
        self.a3_image_entry.state(state)

    def refresh_ports(self):
        """重新枚举串口；下拉框保留「自动检测」选项。"""
        values = ['自动检测']
        self._port_map = {}
        try:
            from serial.tools import list_ports
            for p in sorted(list_ports.comports(), key=lambda x: x.device):
                desc = (p.description or '').strip()
                label = '%s — %s' % (p.device, desc) if desc else p.device
                values.append(label)
                self._port_map[label] = p.device
        except Exception as exc:
            self._log('枚举串口失败：%r\n' % (exc,), 'warn')
        for box in self._port_boxes:
            box['values'] = values
        if self.port_var.get() not in values:
            self.port_var.set('自动检测')
        found = len(values) - 1
        self._log('串口：%d 个%s\n'
                  % (found, '' if found else '（未发现，可插好桥接板后点刷新）'),
                  'ok' if found else 'warn')

    # ---- 日志/进度/运行 ---------------------------------------------------
    def _log(self, text, tag=''):
        self.log_text.configure(state='normal')
        self.log_text.insert('end', text, tag)
        self.log_text.see('end')
        self.log_text.configure(state='disabled')

    def _clear_log(self):
        self.log_text.configure(state='normal')
        self.log_text.delete('1.0', 'end')
        self.log_text.configure(state='disabled')

    def _reset_progress(self):
        self.pb.configure(mode='determinate', maximum=100, value=0)
        self.plabel.configure(text='进度: -')

    def _progress(self, i, n):
        if n <= 0:
            return
        self.pb.configure(mode='determinate', maximum=n, value=i)
        self.plabel.configure(text='进度: %d/%d (%.0f%%)' % (i, n, i * 100.0 / n))

    def _set_busy(self, busy):
        for b in self.buttons:
            b.state(['disabled'] if busy else ['!disabled'])
        self.btn_stop.state(['!disabled'] if busy else ['disabled'])

    def _run(self, argv, on_done=None, capture=False, cwd=None):
        if self.proc is not None:
            self._log('已有命令在运行，请等待结束或点「停止」。\n', 'warn')
            return
        self.captured = [] if capture else None
        self.on_done = on_done
        self.status_var.set('运行中…')
        self._reset_progress()
        self._log('\n$ ' + ' '.join(argv) + '\n', 'cmd')
        self._set_busy(True)
        try:
            self.proc = subprocess.Popen(
                argv, cwd=str(cwd or ROOT), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding='utf-8',
                errors='replace', bufsize=1, creationflags=CREATE_NO_WINDOW)
        except Exception as exc:
            self.proc = None
            self._log('无法启动进程：%r\n' % (exc,), 'err')
            self.status_var.set('启动失败')
            self._set_busy(False)
            return
        self.q = queue.Queue()
        threading.Thread(target=self._reader, args=(self.proc, self.q),
                         daemon=True).start()

    def _reader(self, proc, q):
        for line in proc.stdout:
            q.put(('line', line.rstrip('\r\n')))
        q.put(('done', proc.wait()))

    def _poll(self):
        q = self.q
        if q is not None:
            while True:
                try:
                    kind, data = q.get_nowait()
                except queue.Empty:
                    break
                if kind == 'line':
                    self._handle_line(data)
                else:
                    self._finish(data)
                    break
        self.root.after(80, self._poll)

    def _handle_line(self, line):
        low = line.lower()
        if any(k in line for k in ('FAIL', 'ERROR', 'refused', 'truncated',
                                   'Traceback', '错误')):
            tag = 'err'
        elif 'OKAY' in line or 'SUCCESS' in line or 'MATCH' in line:
            tag = 'ok'
        elif 'gave up' in low or 'warn' in low:
            tag = 'warn'
        else:
            tag = ''
        self._log(line + '\n', tag)
        if self.captured is not None:
            self.captured.append(line)

        m = RE_DUMP.search(line) or RE_FLASH.search(line)
        if m:
            self._progress(int(m.group(1)), int(m.group(2)))
            return
        m = RE_A3.search(line)
        if m:
            self._progress(int(m.group(1)), int(m.group(2)))

    def _finish(self, rc):
        if self.captured is not None:
            self.last_output = '\n'.join(self.captured)
        self._log('--- 进程结束 rc=%d ---\n' % rc, 'ok' if rc == 0 else 'err')
        self.proc = None
        self.q = None
        self.btn_stop.state(['disabled'])
        self._set_busy(False)
        self.status_var.set('完成' if rc == 0 else '失败（rc=%d）' % rc)
        cb = self.on_done
        self.on_done = None
        if cb:
            try:
                cb(rc)
            except Exception as exc:
                self._log('回调出错：%r\n' % (exc,), 'err')

    def do_stop(self):
        if self.proc is not None:
            self._log('已请求停止。\n', 'warn')
            try:
                self.proc.kill()
            except Exception:
                pass

    # ---- 参数辅助 ---------------------------------------------------------
    def _need(self, var, label):
        v = var.get().strip()
        if not v:
            raise ValueError('请填写%s' % label)
        return v

    def _need_zone(self):
        return self._need(self.flash_zone, '分区名 zone')

    # ---- 设备页动作 -------------------------------------------------------
    def do_devices(self):
        self._run([PY, '-u', str(A7C_FB), 'devices'])

    def do_info(self):
        self._run([PY, '-u', str(A7C_FB), 'info'])

    def do_storage(self):
        self._run([PY, '-u', str(A7C_FB), 'storage'])

    def do_getvar(self):
        try:
            name = self._need(self.getvar_var, 'getvar 变量名')
        except ValueError as exc:
            messagebox.showerror('参数', str(exc), parent=self.root)
            return
        self._run([PY, '-u', str(A7C_FB), 'getvar', name])

    def do_partition(self):
        self._run([PY, '-u', str(A7C_FB), 'partition'])

    def do_partition_save(self):
        path = filedialog.asksaveasfilename(
            parent=self.root, title='保存分区表', initialdir=str(OUT_DIR),
            initialfile='parts.txt', defaultextension='.txt',
            filetypes=[('文本', '*.txt'), ('所有文件', '*.*')])
        if not path:
            return
        try:
            abs_path, _ = repo_rel(path)
        except ValueError as exc:
            messagebox.showerror('路径', str(exc), parent=self.root)
            return
        self._part_save_path = abs_path
        self._run([PY, '-u', str(A7C_FB), 'partition'],
                  self._after_partition_save, capture=True)

    def _after_partition_save(self, rc):
        if rc != 0:
            return
        p = self._part_save_path
        p.write_text(self.last_output + '\n', encoding='utf-8')
        self._log('分区表已保存：%s\n' % p, 'ok')

    # ---- 读取页动作 -------------------------------------------------------
    def _dump_argv(self, out_rel, zone, off, length):
        argv = [PY, '-u', str(A7C_FB), 'dump', zone, off]
        if length:
            argv.append(length)
        argv += ['-o', out_rel]
        sl = self.dump_slice.get().strip()
        if sl:
            argv += ['--slice', sl]
        rt = self.dump_retries.get().strip()
        if rt:
            argv += ['--retries', rt]
        if self.dump_single.get():
            argv.append('--single')
        if self.dump_resume.get():
            argv.append('--resume')
        return argv

    def do_dump(self):
        try:
            zone = self._need(self.dump_zone, '分区名')
            off = self._need(self.dump_off, '偏移')
            length = self.dump_len.get().strip()
            _, out_rel = repo_rel(self.dump_out.get())
        except ValueError as exc:
            messagebox.showerror('参数', str(exc), parent=self.root)
            return
        self._run(self._dump_argv(out_rel, zone, off, length))

    def do_armed(self):
        self._run([PY, '-u', str(A7C_FB), 'armed'])

    def do_upload(self):
        try:
            _, out_rel = repo_rel(self.upload_out.get())
        except ValueError as exc:
            messagebox.showerror('参数', str(exc), parent=self.root)
            return
        self._run([PY, '-u', str(A7C_FB), 'upload', out_rel])

    # ---- 写入页动作 -------------------------------------------------------
    def _flash_ready(self):
        if not self.flash_confirm.get():
            messagebox.showwarning(
                '未确认', '请先勾选「我已确认：向相机 flash 写入」。',
                parent=self.root)
            return None
        try:
            zone = self._need_zone()
            if not zone_valid(zone):
                raise ValueError('不是合法的分区名：%s（应为 nflasha<N>）'
                                 % zone)
            _, file_rel = repo_rel(self.flash_file.get(), must_exist=True)
        except ValueError as exc:
            messagebox.showerror('参数', str(exc), parent=self.root)
            return None
        return zone, file_rel

    def _confirm_write(self, verb, zone, file_rel):
        return messagebox.askyesno(
            '确认写入 flash',
            '即将执行：%s %s\n源文件：%s\n\n'
            '目标范围由设备按实时分区表解析；设备端会读回比对。\n'
            '继续？' % (verb, zone, file_rel),
            icon='warning', parent=self.root)

    def do_flash(self):
        ready = self._flash_ready()
        if not ready:
            return
        zone, file_rel = ready
        if not self._confirm_danger([zone]):
            return
        if not self._confirm_write('flash', zone, file_rel):
            return
        self._run([PY, '-u', str(A7C_FB), 'flash', zone, '-f', file_rel])

    def do_flashpart(self):
        ready = self._flash_ready()
        if not ready:
            return
        zone, file_rel = ready
        if not self._confirm_danger([zone]):
            return
        if not self._confirm_write('flash-part', zone, file_rel):
            return
        self._run([PY, '-u', str(A7C_FB), 'flash-part', zone, '-f', file_rel])

    # ---- 诊断页动作 -------------------------------------------------------
    def do_darwin(self):
        argv = [PY, '-u', str(A7C_FB), 'darwin']
        extra = self.darwin_args.get().strip()
        if extra:
            argv.append(extra)
        self._run(argv)

    def do_peek(self):
        specs = self.peek_var.get().split()
        if not specs:
            messagebox.showerror('参数', '请填写至少一个 addr[:len]',
                                 parent=self.root)
            return
        self._run([PY, '-u', str(A7C_FB), 'peek'] + specs)

    def do_reboot(self):
        if not messagebox.askyesno(
                'reboot', 'reboot 会让载荷回 OKAY 后断开 D+，'
                '当前 fastboot 会话结束。继续？', parent=self.root):
            return
        self._run([PY, '-u', str(A7C_FB), 'reboot'])

    def do_selftest(self):
        self._run([PY, '-u', str(A7C_FB), 'selftest'])

    # ---- 注入页动作 -------------------------------------------------------
    def _inject_argv(self, send):
        diag = self.a3_probe.get() or self.a3_entry.get()
        argv = [PY, '-u', str(A3PUSH)]
        if not diag:
            _, img_rel = repo_rel(self.a3_image.get(), must_exist=True)
            argv.append(img_rel)
        mode = self.a3_mode.get()
        if mode == 'cold':
            argv += ['--cold', '--no-prompt']
        elif mode == 'stream':
            argv += ['--stream', self._need(self.a3_stream, '流式秒数'),
                     '--no-prompt']
        if self.a3_probe.get():
            argv.append('--probe')
        if self.a3_entry.get():
            argv.append('--entry-test')
        expect = self.a3_expect.get().strip()
        if expect:
            argv += ['--expect', expect]
        port = self._port_map.get(self.port_var.get())
        if port:
            argv += ['-p', port]
        if send:
            argv.append('--send')
        return argv

    # ---- 简单使用 ---------------------------------------------------------
    def _resolve_port(self):
        return self._port_map.get(self.port_var.get()) or rp2040_port()

    def _run_steps(self, steps, cwd, done=None):
        if not steps:
            if done:
                done(0)
            return

        def after(rc):
            if rc != 0:
                if done:
                    done(rc)
            else:
                self._run_steps(steps[1:], cwd, done)

        self._run(steps[0], cwd=cwd, on_done=after)

    def do_simple_detect(self):
        self.simple_fw_state.set('检测中…')
        try:
            from serial.tools import list_ports
            ports = sorted(list_ports.comports(), key=lambda x: x.device)
        except Exception as exc:
            self._log('枚举串口失败：%r\n' % (exc,), 'err')
            self.simple_fw_state.set('枚举失败')
            return
        self._log('串口 %d 个：\n' % len(ports), 'cmd')
        rp = ''
        for p in ports:
            vid = '%04X' % p.vid if p.vid is not None else '----'
            pid = '%04X' % p.pid if p.pid is not None else '----'
            hit = p.vid == RP2040_VID
            if hit and not rp:
                rp = p.device
            self._log('  %s  %s:%s  %s%s\n'
                      % (p.device, vid, pid, p.description or '',
                         '   <- RP2040' if hit else ''),
                      'ok' if hit else '')
        if rp and self.port_var.get() == '自动检测':
            for label, dev in self._port_map.items():
                if dev == rp:
                    self.port_var.set(label)
                    break
        self.simple_fw_state.set('端口 %s' % (rp or '未发现 RP2040'))
        argv = [PY, '-u', str(HOST_CONTROL)]
        if rp:
            argv += ['-p', rp]
        argv.append('ping')
        self._run(argv, capture=True, on_done=self._after_simple_ping)

    def _after_simple_ping(self, rc):
        out = self.last_output or ''
        if rc == 0 and '[ok] ping' in out:
            self.simple_fw_state.set('通信正常')
            self._log('RP2040 通信正常。\n', 'ok')
        else:
            self.simple_fw_state.set('通信失败 rc=%d' % rc)
            self._log('RP2040 通信检测失败。\n', 'err')

    def do_simple_build_fw(self):
        cli = arduino_cli()
        if not cli:
            messagebox.showerror(
                '编译固件', '找不到 arduino-cli。\n请先安装并加入 PATH。',
                parent=self.root)
            return
        if not FW_DIR.exists():
            messagebox.showerror('编译固件', '找不到 %s' % FW_DIR,
                                 parent=self.root)
            return
        steps = []
        pio = find_pioasm()
        if pio:
            steps.append([pio, '-o', 'c-sdk', 'a7c_serialboot.pio',
                          'a7c_serialboot.pio.h'])
        else:
            self._log('未找到 pioasm，跳过 PIO 头生成（沿用已有 .pio.h）。\n',
                      'warn')
        # 定版固件是开漏波形（OPEN_DRAIN），与本目录预置的 .uf2 一致
        steps.append([cli, 'compile', '--fqbn', FQBN,
                      '--build-path', 'build',
                      '--build-property',
                      'compiler.cpp.extra_flags=-DOPEN_DRAIN', '.'])
        self.simple_fw_state.set('编译中…')
        self._run_steps(steps, FW_DIR, done=self._after_build_fw)

    def _after_build_fw(self, rc):
        if rc == 0:
            self.simple_fw_state.set('编译完成')
            self._log('固件编译完成（build\\）。\n', 'ok')
        else:
            self.simple_fw_state.set('编译失败 rc=%d' % rc)
            messagebox.showerror('编译固件', 'arduino-cli 返回 %d，详见日志。'
                                 % rc, parent=self.root)

    def do_simple_flash_fw(self):
        cli = arduino_cli()
        if not cli:
            messagebox.showerror(
                '推送固件', '找不到 arduino-cli。\n请先安装并加入 PATH。',
                parent=self.root)
            return
        port = self._resolve_port()
        if not port:
            messagebox.showerror('推送固件', '未找到 RP2040 串口，'
                                 '请插好桥接板后点「刷新」。',
                                 parent=self.root)
            return
        self.simple_fw_state.set('推送中（%s）…' % port)
        self._run([cli, 'upload', '--fqbn', FQBN, '--port', port,
                   '--input-dir', 'build', '.'], cwd=FW_DIR,
                  on_done=self._after_flash_fw)

    def _after_flash_fw(self, rc):
        if rc == 0:
            self.simple_fw_state.set('推送完成')
            self._log('固件已推送，板子会重新枚举；可再点「检测」。\n', 'ok')
        else:
            self.simple_fw_state.set('推送失败 rc=%d' % rc)
            messagebox.showerror('推送固件', 'arduino-cli upload 返回 %d，'
                                 '详见日志。' % rc, parent=self.root)

    def _pick_simple_payload(self):
        p = filedialog.askopenfilename(
            parent=self.root, title='选择 .a3 载荷',
            initialdir=str(OUT_DIR if OUT_DIR.exists() else ROOT),
            filetypes=[('A3 载荷', '*.a3'), ('所有文件', '*.*')])
        if not p:
            return
        try:
            _, rel = repo_rel(p, must_exist=True)
        except ValueError as exc:
            messagebox.showerror('路径', str(exc), parent=self.root)
            return
        self.simple_payload.set(rel)

    def do_simple_inject(self):
        try:
            _, rel = repo_rel(self.simple_payload.get(), must_exist=True)
        except ValueError as exc:
            messagebox.showerror('载荷', str(exc), parent=self.root)
            return
        mode = self.simple_mode.get()
        argv = [PY, '-u', str(A3PUSH), rel]
        if mode.startswith('冷启动'):
            argv += ['--cold', '--no-prompt']
        elif mode.startswith('流式'):
            try:
                float(self.simple_stream.get())
            except ValueError:
                messagebox.showerror('流式注入', '秒数不是数字。',
                                     parent=self.root)
                return
            argv += ['--stream', self.simple_stream.get().strip(),
                     '--no-prompt']
        port = self._resolve_port()
        if port:
            argv += ['-p', port]
        argv += ['--expect', '18d1:4ee0', '--send']
        if not messagebox.askyesno(
                '注入载荷',
                '请确认：\n'
                '1) 相机已断电（电池已取出）\n'
                '2) RP2040 桥接板已接好并连到相机\n'
                '3) 串口没有被其它程序占用\n\n'
                '点「是」开始发送；冷启动模式下随后装上电池并开机。',
                parent=self.root):
            return
        self._wait_active = False
        self.simple_inject_state.set('注入中…')
        self._run(argv, capture=True, on_done=self._after_simple_inject)

    def _after_simple_inject(self, rc):
        out = self.last_output or ''
        if rc != 0:
            self.simple_inject_state.set('注入失败 rc=%d' % rc)
            messagebox.showerror('注入失败', 'a3push 返回 %d，详见日志。'
                                 % rc, parent=self.root)
            return
        hit = '[a3] SUCCESS' in out
        self.simple_inject_state.set(
            '已发送%s' % ('，当前已看到 18d1:4ee0' if hit else '，等待换线'))
        if not messagebox.askokcancel(
                '注入完成',
                '载荷已发送。\n\n请把相机 USB 线改为直连电脑'
                '（不再经过桥接板），相机保持开机。\n\n'
                '点「确定」开始等待 18d1:4ee0 枚举。',
                parent=self.root):
            return
        self.start_wait_fastboot()

    def start_wait_fastboot(self):
        if self._wait_active:
            return
        self._wait_active = True
        self._wait_deadline = time.time() + FASTBOOT_WAIT
        self.simple_inject_state.set('等待 fastboot 设备 18d1:4ee0 …')
        self._log('等待 fastboot 设备 18d1:4ee0 …\n', 'cmd')
        self._wait_tick()

    def _wait_tick(self):
        if not self._wait_active:
            return
        if fastboot_present():
            self._wait_active = False
            self._fastboot_ready = True
            self.simple_inject_state.set('fastboot 设备已枚举')
            self.simple_fb_state.set('fastboot 就绪')
            self._log('已枚举 18d1:4ee0。\n', 'ok')
            messagebox.showinfo(
                'fastboot 就绪',
                '已检测到 fastboot 设备 18d1:4ee0。\n'
                '接下来自动执行一次 darwin。', parent=self.root)
            self.do_simple_darwin()
            return
        if time.time() >= self._wait_deadline:
            self._wait_active = False
            self.simple_inject_state.set('等待超时')
            self._log('等待 18d1:4ee0 超时。\n', 'warn')
            messagebox.showwarning(
                '等待超时',
                '%d 秒内没有检测到 18d1:4ee0。\n'
                '检查 USB 线/端口后可点「等待 fastboot 设备」重试。'
                % FASTBOOT_WAIT, parent=self.root)
            return
        self.root.after(700, self._wait_tick)

    def do_simple_darwin(self):
        if self.proc is not None:
            self._log('已有命令在运行，请稍后再执行 darwin。\n', 'warn')
            return
        self.simple_fb_state.set('darwin 中…')
        self._run([PY, '-u', str(A7C_FB), 'darwin'], capture=True,
                  on_done=self._after_simple_darwin)

    def _after_simple_darwin(self, rc):
        if rc == 0:
            self.simple_fb_state.set('darwin OK，读取分区表…')
            self._log('darwin 基线完成。\n', 'ok')
        else:
            # README §4.5: the first exchange on an idle link may fail, but the
            # partition table is still readable, so try it either way.
            self.simple_fb_state.set('darwin 失败 rc=%d，仍读取分区表…' % rc)
            self._log('darwin 返回 %d；继续读取分区表。\n' % rc, 'warn')
        self._refresh_zones()

    def _refresh_zones(self):
        self._run([PY, '-u', str(A7C_FB), 'partition'], capture=True,
                  on_done=self._after_zones)

    def _after_zones(self, rc):
        if rc != 0:
            self.simple_fb_state.set('分区表读取失败 rc=%d' % rc)
            self._log('分区表读取失败，备份时可手动输入分区名。\n', 'warn')
            return
        rows = []
        for line in (self.last_output or '').splitlines():
            m = re.match(r'\s*(nflasha\d+)\s+([0-9A-Fa-f]{8})\s+'
                         r'([0-9A-Fa-f]{8})', line)
            if m:
                rows.append((m.group(1), int(m.group(3), 16)))
        if not rows:
            self.simple_fb_state.set('分区表未解析，可手动输入')
            self._log('未能从输出中解析分区表。\n', 'warn')
            return
        self.zone_rows = rows
        self._zone_size = dict(rows)
        names = [r[0] for r in rows]
        # 备份（dump）只读，恢复（flash-part）会写；两者都列出全表。
        # nflasha1/5 属高风险，不禁止，写入前由 _confirm_danger 强制确认。
        self.simple_zone_box['values'] = names
        self.simple_restore_box['values'] = names
        self.batch_zone_box['values'] = names
        # 不替用户预选：表读完后自己选，避免把"猜的默认值"当成真分区。
        # 只有之前选过、但新表里已不存在的值才清空。
        for var in (self.simple_zone, self.simple_restore_zone,
                    self.batch_zone):
            if var.get().strip() and var.get() not in names:
                var.set('')
        self.simple_fb_state.set('就绪（%d 个分区，请选目标）' % len(rows))
        self._log('分区表：%d 个分区。\n' % len(rows), 'ok')

    def _on_simple_zone(self, event=None):
        zone = self.simple_zone.get().strip()
        out = self.simple_backup_out.get().strip()
        if zone and (not out or out.startswith('out\\')):
            self.simple_backup_out.set('out\\%s.bin' % zone)

    def _pick_simple_backup(self):
        zone = self.simple_zone.get().strip() or 'backup'
        p = filedialog.asksaveasfilename(
            parent=self.root, title='备份输出',
            initialdir=str(OUT_DIR if OUT_DIR.exists() else ROOT),
            initialfile='%s.bin' % zone, defaultextension='.bin',
            filetypes=[('二进制', '*.bin'), ('所有文件', '*.*')])
        if not p:
            return
        try:
            _, rel = repo_rel(p)
        except ValueError as exc:
            messagebox.showerror('路径', str(exc), parent=self.root)
            return
        self.simple_backup_out.set(rel)

    def _pick_simple_restore(self):
        p = filedialog.askopenfilename(
            parent=self.root, title='选择恢复文件',
            initialdir=str(OUT_DIR if OUT_DIR.exists() else ROOT),
            filetypes=[('二进制', '*.bin'), ('所有文件', '*.*')])
        if not p:
            return
        try:
            _, rel = repo_rel(p, must_exist=True)
        except ValueError as exc:
            messagebox.showerror('路径', str(exc), parent=self.root)
            return
        self.simple_restore_file.set(rel)

    def do_simple_backup(self):
        zone = self.simple_zone.get().strip()
        if not zone:
            messagebox.showwarning(
                '备份',
                '还没有分区表。请先点「刷新分区表」（或走一遍 darwin），'
                '然后在下拉里选分区。', parent=self.root)
            return
        if not zone_valid(zone):
            messagebox.showerror(
                '备份', '不是合法的分区名：%s（应为 nflasha<N>）' % zone,
                parent=self.root)
            return
        try:
            out_abs, rel = repo_rel(self.simple_backup_out.get().strip()
                                    or 'out\\%s.bin' % zone)
        except ValueError as exc:
            messagebox.showerror('路径', str(exc), parent=self.root)
            return
        size = self._zone_size.get(zone)
        argv = [PY, '-u', str(A7C_FB), 'dump', zone]
        if size:
            argv += ['0', str(size)]
        else:
            self._log('未知分区大小，按整段流导出（可能不适合大分区）。\n',
                      'warn')
        argv += ['-o', rel]
        self.simple_fb_state.set('备份 %s 中…' % zone)
        self._run(argv, on_done=lambda rc: self._after_backup(rc, zone, out_abs))

    def _after_backup(self, rc, zone, out_abs):
        if rc == 0 and out_abs.exists():
            self.simple_fb_state.set('备份完成')
            self._log('备份完成：%s（%d B）\n'
                      % (out_abs, out_abs.stat().st_size), 'ok')
            messagebox.showinfo(
                '备份完成', '%s\n%d 字节' % (out_abs, out_abs.stat().st_size),
                parent=self.root)
        else:
            self.simple_fb_state.set('备份失败 rc=%d' % rc)
            messagebox.showerror('备份失败', '%s 备份返回 %d，详见日志。'
                                 % (zone, rc), parent=self.root)

    def do_simple_backup_all(self):
        rows = [(n, s) for n, s in self.zone_rows if s > 0]
        if not rows:
            messagebox.showwarning(
                '备份全部分区',
                '还没有分区表。请先点「刷新分区表」（或先执行 darwin）。',
                parent=self.root)
            return
        d = filedialog.askdirectory(
            parent=self.root, title='选择备份目录（每个分区一个 .bin）',
            initialdir=str(OUT_DIR if OUT_DIR.exists() else ROOT))
        if not d:
            return
        try:
            dir_abs, dir_rel = repo_rel(d)
        except ValueError as exc:
            messagebox.showerror('路径', str(exc), parent=self.root)
            return
        total = sum(s for _, s in rows)
        if not messagebox.askyesno(
                '备份全部分区',
                '将把 %d 个分区逐个 dump 到：\n%s\n\n'
                '合计约 %s。分区越大耗时越久；中途失败会停下并汇总，'
                '已完成的文件保留。\n\n开始？'
                % (len(rows), dir_abs, human_size(total)),
                icon='warning', parent=self.root):
            return
        try:
            dir_abs.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror('目录', '无法创建目录：%r' % (exc,),
                                 parent=self.root)
            return
        self._backup_queue = list(rows)
        self._backup_dir = dir_abs
        self._backup_dir_rel = dir_rel.rstrip('/')
        self._backup_total = len(rows)
        self._backup_ok = []
        self._backup_fail = []
        self._backup_rest = []
        self.simple_backup_all_state.set('备份 0/%d' % self._backup_total)
        self._backup_next()

    def _backup_next(self):
        if not self._backup_queue:
            self._finish_backup_all()
            return
        zone, size = self._backup_queue.pop(0)
        done = self._backup_total - len(self._backup_queue)
        self.simple_backup_all_state.set(
            '备份 %d/%d：%s' % (done, self._backup_total, zone))
        rel = '%s/%s.bin' % (self._backup_dir_rel, zone)
        out_abs = self._backup_dir / ('%s.bin' % zone)
        argv = [PY, '-u', str(A7C_FB), 'dump', zone, '0', str(size),
                '-o', rel]
        self._run(argv, on_done=lambda rc: self._after_backup_item(
            rc, zone, size, out_abs))

    def _after_backup_item(self, rc, zone, size, out_abs):
        if rc == 0 and out_abs.exists() and out_abs.stat().st_size == size:
            self._backup_ok.append(zone)
            self._backup_next()
            return
        self._backup_fail.append(zone)
        self._backup_rest = [z for z, _ in self._backup_queue]
        self._backup_queue = []
        self._log('备份 %s 失败（rc=%d），停止。\n' % (zone, rc), 'err')
        self._finish_backup_all()

    def _finish_backup_all(self):
        ok, bad = len(self._backup_ok), len(self._backup_fail)
        self.simple_backup_all_state.set('备份结束：成功 %d，失败 %d'
                                         % (ok, bad))
        lines = ['目录：%s' % self._backup_dir,
                 '成功：%d 个' % ok]
        if bad:
            lines.append('失败：%s' % ', '.join(self._backup_fail))
        if self._backup_rest:
            lines.append('未执行：%s' % ', '.join(self._backup_rest))
        self._log('\n'.join(lines) + '\n', 'ok' if not bad else 'warn')
        (messagebox.showinfo if not bad
         else messagebox.showwarning)('备份全部分区', '\n'.join(lines),
                                      parent=self.root)

    def do_simple_restore(self):
        zone = self.simple_restore_zone.get().strip()
        if not zone:
            messagebox.showwarning(
                '恢复分区',
                '还没有分区表。请先点「刷新分区表」（或走一遍 darwin），'
                '然后在「恢复分区」下拉里选目标。', parent=self.root)
            return
        if not zone_valid(zone):
            messagebox.showerror(
                '恢复分区', '不是合法的分区名：%s（应为 nflasha<N>）'
                % (zone or '（空）'), parent=self.root)
            return
        try:
            f_abs, rel = repo_rel(self.simple_restore_file.get(),
                                  must_exist=True)
        except ValueError as exc:
            messagebox.showerror('恢复文件', str(exc), parent=self.root)
            return
        note = ''
        size = self._zone_size.get(zone)
        if size and f_abs.stat().st_size != size:
            note = ('\n\n注意：文件 %d B，分区 %d B，两者不一致。'
                    % (f_abs.stat().st_size, size))
        if not self._confirm_danger([zone]):
            return
        if not messagebox.askyesno(
                '恢复分区',
                '即将把\n%s\n写入分区 %s（flash-part）。\n\n'
                '设备会逐块读回比对。确定继续？%s' % (f_abs, zone, note),
                parent=self.root):
            return
        argv = [PY, '-u', str(A7C_FB), 'flash-part', zone, '-f', rel]
        if size:
            argv += ['--size', str(size)]
        self.simple_fb_state.set('恢复 %s 中…' % zone)
        self._run(argv, on_done=lambda rc: self._after_restore(rc, zone))

    def _after_restore(self, rc, zone):
        if rc == 0:
            self.simple_fb_state.set('恢复完成')
            self._log('恢复完成：%s\n' % zone, 'ok')
        else:
            self.simple_fb_state.set('恢复失败 rc=%d' % rc)
            messagebox.showerror('恢复失败', '%s 恢复返回 %d，详见日志。'
                                 % (zone, rc), parent=self.root)

    # ---- 批量恢复 ---------------------------------------------------------
    def _pick_batch_dir(self):
        d = filedialog.askdirectory(
            parent=self.root, title='选择包含 .bin 的目录',
            initialdir=str(OUT_DIR if OUT_DIR.exists() else ROOT))
        if d:
            self.batch_dir.set(d)

    def _batch_add(self, path):
        try:
            abs_p, rel = repo_rel(path, must_exist=True)
        except ValueError as exc:
            self._log('跳过 %s：%s\n' % (path, exc), 'warn')
            return
        if any(it['rel'] == rel for it in self._batch_items.values()):
            return
        size = abs_p.stat().st_size
        stem = abs_p.stem
        zone = stem if zone_valid(stem) else ''
        if not zone:
            state = '需选择分区'
        elif zone_danger(zone):
            state = '待恢复（高风险）'
        else:
            state = '待恢复'
        self._batch_seq += 1
        iid = 'r%d' % self._batch_seq
        self.batch_tree.insert('', 'end', iid=iid,
                               values=(rel, zone or '（未指定）',
                                       human_size(size), state))
        self._batch_items[iid] = {'iid': iid, 'path': abs_p, 'rel': rel,
                                  'zone': zone, 'size': size}
        self._batch_state()

    def _batch_state(self):
        items = list(self._batch_items.values())
        ready = sum(1 for it in items if it['zone'])
        self.batch_state.set('%d 个文件，%d 个已指定分区'
                             % (len(items), ready))

    def _batch_update_row(self, it, state):
        self.batch_tree.item(it['iid'],
                             values=(it['rel'], it['zone'] or '（未指定）',
                                     human_size(it['size']), state))

    def do_batch_scan(self):
        d = self.batch_dir.get().strip()
        try:
            abs_d, _ = repo_rel(d, must_exist=True)
        except ValueError as exc:
            messagebox.showerror('批量恢复', str(exc), parent=self.root)
            return
        if not abs_d.is_dir():
            messagebox.showerror('批量恢复', '不是目录：\n%s' % abs_d,
                                 parent=self.root)
            return
        files = sorted(abs_d.glob('*.bin'))
        if not files:
            messagebox.showwarning('批量恢复', '目录里没有 .bin 文件。',
                                   parent=self.root)
            return
        before = len(self._batch_items)
        for f in files:
            self._batch_add(str(f))
        self._log('扫描 %s：%d 个 .bin，新增 %d 个。\n'
                  % (abs_d, len(files), len(self._batch_items) - before),
                  'ok')

    def do_batch_add(self):
        ps = filedialog.askopenfilenames(
            parent=self.root, title='选择要恢复的 .bin（可多选）',
            initialdir=str(OUT_DIR if OUT_DIR.exists() else ROOT),
            filetypes=[('二进制', '*.bin'), ('所有文件', '*.*')])
        for p in ps or ():
            self._batch_add(p)

    def do_batch_set_zone(self):
        sel = self.batch_tree.selection()
        if not sel:
            messagebox.showwarning('批量恢复', '先在列表里选中一行或多行。',
                                   parent=self.root)
            return
        zone = self.batch_zone.get().strip()
        if not zone:
            messagebox.showwarning(
                '批量恢复',
                '分区下拉是空的。请先点「刷新分区表」，再选择分区。',
                parent=self.root)
            return
        for iid in sel:
            it = self._batch_items.get(iid)
            if not it:
                continue
            it['zone'] = zone
            self._batch_update_row(
                it, '待恢复（高风险）' if zone_danger(zone) else '待恢复')
        self._batch_state()

    def do_batch_remove(self):
        for iid in self.batch_tree.selection():
            self.batch_tree.delete(iid)
            self._batch_items.pop(iid, None)
        self._batch_state()

    def do_batch_clear(self):
        for iid in list(self._batch_items):
            self.batch_tree.delete(iid)
        self._batch_items = {}
        self._batch_state()

    def do_batch_start(self):
        items = [self._batch_items[iid]
                 for iid in self.batch_tree.get_children() if iid in self._batch_items]
        if not items:
            messagebox.showwarning('批量恢复', '列表是空的。', parent=self.root)
            return
        missing = [it['rel'] for it in items if not it['zone']]
        if missing:
            messagebox.showwarning(
                '批量恢复',
                '这些文件还没指定分区。先点「刷新分区表」，选中行后用下方'
                '下拉框「应用到选中」：\n\n'
                + '\n'.join(missing[:12])
                + ('\n…' if len(missing) > 12 else ''), parent=self.root)
            return
        bad_name = [it['rel'] for it in items if not zone_valid(it['zone'])]
        if bad_name:
            messagebox.showerror(
                '批量恢复',
                '这些目标分区名不合法：\n\n' + '\n'.join(bad_name),
                parent=self.root)
            return
        plan = ['%2d) %-28s -> %-11s %s%s'
                % (i + 1, it['rel'], it['zone'], human_size(it['size']),
                   '  [高风险]' if zone_danger(it['zone']) else '')
                for i, it in enumerate(items)]
        if not messagebox.askyesno(
                '确认批量恢复',
                '将按下列顺序逐个 flash-part：\n\n%s\n\n'
                '设备会逐块写回并读回比对；任一项失败即停止，其余不动。\n'
                '确定开始？' % '\n'.join(plan),
                icon='warning', parent=self.root):
            return
        if not self._confirm_danger([it['zone'] for it in items],
                                    token='DANGER'):
            return
        self._batch_queue = list(items)
        self._batch_total = len(items)
        self._batch_fail = []
        for it in items:
            self._batch_update_row(it, '排队中')
        self._batch_next()

    def _batch_next(self):
        if not self._batch_queue:
            self._finish_batch()
            return
        it = self._batch_queue.pop(0)
        done = self._batch_total - len(self._batch_queue)
        self.batch_state.set('恢复 %d/%d：%s'
                             % (done, self._batch_total, it['zone']))
        self._batch_update_row(it, '恢复中…')
        argv = [PY, '-u', str(A7C_FB), 'flash-part', it['zone'],
                '-f', it['rel']]
        size = self._zone_size.get(it['zone'])
        if size:
            argv += ['--size', str(size)]
        self._run(argv, on_done=lambda rc: self._after_batch_item(rc, it))

    def _after_batch_item(self, rc, it):
        if rc == 0:
            self._batch_update_row(it, '完成')
            self._batch_next()
            return
        self._batch_update_row(it, '失败 rc=%d' % rc)
        self._batch_fail.append(it)
        self._finish_batch()

    def _finish_batch(self):
        rest = list(self._batch_queue)
        for it in rest:
            self._batch_update_row(it, '未执行')
        ok = self._batch_total - len(self._batch_fail) - len(rest)
        self.batch_state.set('结束：成功 %d，失败 %d，未执行 %d'
                             % (ok, len(self._batch_fail), len(rest)))
        lines = ['成功：%d' % ok]
        if self._batch_fail:
            lines.append('失败：%s'
                         % ', '.join(it['zone'] for it in self._batch_fail))
        if rest:
            lines.append('未执行：%s' % ', '.join(it['zone'] for it in rest))
        self._log('批量恢复结束。\n' + '\n'.join(lines) + '\n',
                  'ok' if not self._batch_fail else 'warn')
        (messagebox.showinfo if not self._batch_fail
         else messagebox.showwarning)('批量恢复', '\n'.join(lines),
                                      parent=self.root)

    def _run_inject(self, send, confirm_msg):
        try:
            argv = self._inject_argv(send)
        except ValueError as exc:
            messagebox.showerror('参数', str(exc), parent=self.root)
            return
        if send and not messagebox.askyesno(
                '注入载荷', confirm_msg, parent=self.root):
            return
        self._run(argv)

    def do_inject_send(self):
        self._run_inject(
            True,
            '请确认：\n'
            '1) 相机已断电（电池已取出）\n'
            '2) RP2040 桥接板已接好并连到相机\n'
            '3) 串口没有被其它程序占用\n\n'
            '点「是」开始发送；冷启动模式下随后装上电池并开机。')

    def do_inject_plan(self):
        self._run_inject(False, '')

    def do_build(self):
        mode = self.build_mode.get()
        switch, name = BUILD_MODES.get(mode, ('', 'payload'))
        clean = self.build_clean.get()
        if clean and not messagebox.askyesno(
                '清理 out 目录',
                '勾选了 -Clean：构建前会删除整个 out\\ 目录，'
                '包括已导出的 dump、nflasha10.bin 等备份文件。\n\n确定继续？',
                icon='warning', parent=self.root):
            return
        script = ROOT / 'payload' / 'build.ps1'
        if not script.exists():
            messagebox.showerror('构建', '找不到 %s' % script, parent=self.root)
            return
        argv = ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass',
                '-File', str(script)]
        if switch:
            argv.append(switch)
        if clean:
            argv.append('-Clean')
        self._run(argv, on_done=lambda rc: self._after_build(rc, name))

    def _after_build(self, rc, name):
        out = OUT_DIR / (name + '.a3')
        if rc != 0:
            messagebox.showerror('构建失败', 'build.ps1 返回 %d，详见日志。' % rc,
                                 parent=self.root)
            return
        if not out.exists():
            messagebox.showerror('构建失败', '构建结束但未找到 %s' % out,
                                 parent=self.root)
            return
        self.a3_image.set(str(out))
        self._log('构建输出：%s\n' % out, 'ok')
        messagebox.showinfo('构建完成', '输出：\n%s\n\n已填入镜像栏。' % out,
                            parent=self.root)


def selftest():
    fails = 0

    def check(name, cond, detail=''):
        nonlocal fails
        print('%s %s%s' % ('PASS' if cond else 'FAIL', name,
                           (' -- ' + detail) if detail else ''))
        if not cond:
            fails += 1

    check('tkinter import', tk is not None,
          'Tk %s' % getattr(tk, 'TkVersion', '?') if tk else repr(_TK_ERROR))
    for mod, pkg in (('serial', 'pyserial'), ('usb', 'pyusb')):
        try:
            found = importlib.util.find_spec(mod) is not None
        except Exception:
            found = False
        check('module %s' % mod, found, '' if found else 'pip install %s' % pkg)

    check('a7c_fb.py present', A7C_FB.exists(), str(A7C_FB))
    check('a3push.py present', A3PUSH.exists(), str(A3PUSH))
    check('host_control.py present', HOST_CONTROL.exists(), str(HOST_CONTROL))
    build_ps1 = ROOT / 'payload' / 'build.ps1'
    check('build.ps1 present', build_ps1.exists(), str(build_ps1))
    print('     arduino-cli: %s' % (arduino_cli() or '未找到（固件编译/推送不可用）'))
    print('     pioasm: %s' % (find_pioasm() or '未找到（沿用已有 PIO 头）'))
    print('     RP2040 端口：%s' % (rp2040_port() or '未发现'))
    print('     fastboot 18d1:4ee0：%s' % ('在线' if fastboot_present()
                                        else '未连接'))

    m = RE_DUMP.search('piece +0x001000  16384 B OK  5/768')
    check('dump progress parse', bool(m) and (m.group(1), m.group(2)) == ('5', '768'))
    m = RE_FLASH.search('piece 5/768 +0x001000  16384 B OK')
    check('flash progress parse', bool(m) and (m.group(1), m.group(2)) == ('5', '768'))
    m = RE_A3.search('[a3] 3/7')
    check('a3 progress parse', bool(m) and m.group(1) == '3')

    try:
        _, rel = repo_rel('out')
        check('repo_rel inside', rel == 'out')
    except ValueError:
        check('repo_rel inside', False)
    try:
        repo_rel('C:\\Windows')
        check('repo_rel rejects outside', False)
    except ValueError:
        check('repo_rel rejects outside', True)

    payload = guess_payload()
    print('     payload 候选：%s' % (payload or '（未找到，需先构建 .a3）'))
    return 0 if fails == 0 else 1


def main():
    if '--selftest' in sys.argv[1:]:
        return selftest()
    if tk is None:
        print('tkinter 不可用：%r' % (_TK_ERROR,))
        print('可先用 --selftest 做离线检查。')
        return 1
    root = tk.Tk()
    FastbootGUI(root)
    root.mainloop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
