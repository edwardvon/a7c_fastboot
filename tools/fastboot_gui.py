#!/usr/bin/env python3
"""A7C fastboot 图形工具（Tkinter 单文件，无额外依赖）。

把 tools/a7c_fb.py 的 fastboot 命令和 tools/a3push.py 的载荷注入包成图形界面：

    设备    devices / info / getvar / storage / partition（可保存分区表）
    读取    dump（偏移、长度、切片、重试、续传）/ upload / armed
    写入    flash（单块）/ flash-part（整分区），双重确认
    诊断    darwin / peek / reboot / selftest
    注入    a3push：默认 / 冷启动 / 流式，支持只发计划、probe、entry-test

所有子进程都在仓库根目录（本文件上两级）执行，输出文件也限定在仓库内；
写入类命令沿用 a7c_fb.py 的双重闸门（仅 -Write 构建、设备端读回比对）。

用法：
    python tools\\fastboot_gui.py            # 打开 GUI
    python tools\\fastboot_gui.py --selftest # 只做离线自检，不碰相机

本文件只负责拼命令行和展示输出，不包含任何设备侧代码。
具体命令语义见 tools/README.md 的 §3（注入）与 §4（fastboot）。
"""

import importlib.util
import queue
import re
import subprocess
import sys
import threading
from pathlib import Path

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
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
OUT_DIR = ROOT / 'out'

# 进度行：flash-part 是 "piece 5/768 ..."，dump 是 "piece +0x... B OK 5/768"
RE_FLASH = re.compile(r'piece\s+(\d+)/(\d+)')
RE_DUMP = re.compile(r'piece\s+\+0x[0-9a-fA-F]+\s+\d+\s*B\s+OK\s+(\d+)/(\d+)')
RE_A3 = re.compile(r'\[a3\]\s+(\d+)/(\d+)\s*$')

HELP_TEXT = """\
本工具只是 tools/a7c_fb.py 与 tools/a3push.py 的图形前端，命令语义以
tools/README.md 为准。要点：

· 路径：-o / -f / upload 的输出都必须在仓库目录内（默认 out\\）。
· dump：每次 arm + upload 一片，默认切片 16384 B（硬件上更长会断）；
  断线会自动重试，--resume 从已有文件末尾继续。
· flush：flash / flash-part 只接受 payload/src/fastboot.c 里 write_zones[]
  白名单中的分区，且只有 build.ps1 -Write 构建的载荷才带写命令。
  设备端每片写完会读回逐字节比对，OKAY 才代表内容一致。
· 注入：a3push 默认只打印记录计划，加 --send 才发送；冷启动要求相机先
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


class FastbootGUI:
    def __init__(self, root):
        self.root = root
        self.proc = None
        self.q = None
        self.on_done = None
        self.captured = []
        self.last_output = ''
        self.buttons = []
        self._build()
        self._poll()
        self._log('A7C fastboot 工具就绪。先「设备 → 检测设备」，'
                  '注入见「注入」页。\n', 'cmd')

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

    # ---- 界面 -------------------------------------------------------------
    def _build(self):
        self.root.title('A7C fastboot 工具')
        self.root.geometry('1000x900')
        self.root.minsize(820, 640)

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
            bottom, height=12, wrap='word', font=('Consolas', 9),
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
        self._build_device_tab(nb)
        self._build_dump_tab(nb)
        self._build_flash_tab(nb)
        self._build_diag_tab(nb)
        self._build_inject_tab(nb)
        self._build_help_tab(nb)

    def _build_device_tab(self, nb):
        tab = ttk.Frame(nb)
        nb.add(tab, text='设备')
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
        tab = ttk.Frame(nb)
        nb.add(tab, text='读取')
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
        tab = ttk.Frame(nb)
        nb.add(tab, text='写入')
        tab.columnconfigure(1, weight=1)

        self.flash_zone = tk.StringVar()
        self.flash_file = tk.StringVar()
        self.flash_confirm = tk.BooleanVar(value=False)

        self._row(tab, 0, '分区名 zone', self.flash_zone)
        self._row(tab, 1, '源文件', self.flash_file,
                  browse=self._pick_flash_file, browse_text='浏览…')
        ttk.Checkbutton(
            tab, text='我已确认：向相机 flash 写入，目标 zone 在白名单内',
            variable=self.flash_confirm).grid(row=2, column=0, columnspan=3,
                                              sticky='w', padx=6, pady=4)

        bar = ttk.Frame(tab)
        bar.grid(row=3, column=0, columnspan=3, sticky='w', pady=6)
        self._btn(bar, 'flash 单块写入', self.do_flash, 18).pack(
            side='left', padx=3)
        self._btn(bar, 'flash-part 整分区', self.do_flashpart, 20).pack(
            side='left', padx=3)

        self._hint(tab, 4,
                   '写入只对 build.ps1 -Write 构建的载荷可用，且只接受 '
                   'payload/src/fastboot.c 中 write_zones[] 的分区。'
                   'flash 要求文件 ≤ 16 KiB；flash-part 按 16 KiB 分块，'
                   '长度必须是 512 的倍数且不超过该 zone。设备端写完会读回比对。')

    def _build_diag_tab(self, nb):
        tab = ttk.Frame(nb)
        nb.add(tab, text='诊断')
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

    def _build_inject_tab(self, nb):
        tab = ttk.Frame(nb)
        nb.add(tab, text='注入')
        tab.columnconfigure(1, weight=1)

        self.a3_image = tk.StringVar(value=guess_payload())
        self.a3_expect = tk.StringVar(value='18d1:4ee0')
        self.a3_mode = tk.StringVar(value='cold')
        self.a3_stream = tk.StringVar(value='60')
        self.a3_probe = tk.BooleanVar(value=False)
        self.a3_entry = tk.BooleanVar(value=False)

        self.a3_image_entry = self._row(tab, 0, '镜像 .a3', self.a3_image,
                                       browse=self._pick_a3, browse_text='浏览…')
        self._row(tab, 1, '期望 VID:PID', self.a3_expect, width=16)

        mode = ttk.LabelFrame(tab, text='发送方式')
        mode.grid(row=2, column=0, columnspan=3, sticky='we', padx=6, pady=4)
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
        probebar.grid(row=3, column=0, columnspan=3, sticky='w', padx=6)
        ttk.Checkbutton(probebar, text='--probe（只读链路诊断）',
                        variable=self.a3_probe,
                        command=self._sync_inject).pack(side='left', padx=(0, 12))
        ttk.Checkbutton(probebar, text='--entry-test（组闭合诊断）',
                        variable=self.a3_entry,
                        command=self._sync_inject).pack(side='left')

        bar = ttk.Frame(tab)
        bar.grid(row=4, column=0, columnspan=3, sticky='w', pady=6)
        self._btn(bar, '发送（--send）', self.do_inject_send, 18).pack(
            side='left', padx=3)
        self._btn(bar, '只看计划', self.do_inject_plan, 14).pack(
            side='left', padx=3)

        self._hint(tab, 5,
                   '发送前相机必须断电、RP2040 桥接板接好。冷启动：点按钮后'
                   '在等待窗口内装上电池并开机。probe / entry-test 不使用镜像。'
                   '默认只打印记录计划，不发送。')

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

    def _run(self, argv, on_done=None, capture=False):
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
                argv, cwd=str(ROOT), stdout=subprocess.PIPE,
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
            _, file_rel = repo_rel(self.flash_file.get(), must_exist=True)
        except ValueError as exc:
            messagebox.showerror('参数', str(exc), parent=self.root)
            return None
        return zone, file_rel

    def _confirm_write(self, verb, zone, file_rel):
        return messagebox.askyesno(
            '确认写入 flash',
            '即将执行：%s %s\n源文件：%s\n\n'
            '只会写入 payload 白名单中的分区，设备端会读回比对。\n'
            '继续？' % (verb, zone, file_rel),
            icon='warning', parent=self.root)

    def do_flash(self):
        ready = self._flash_ready()
        if not ready:
            return
        zone, file_rel = ready
        if not self._confirm_write('flash', zone, file_rel):
            return
        self._run([PY, '-u', str(A7C_FB), 'flash', zone, '-f', file_rel])

    def do_flashpart(self):
        ready = self._flash_ready()
        if not ready:
            return
        zone, file_rel = ready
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
            argv.append('--cold')
        elif mode == 'stream':
            argv += ['--stream', self._need(self.a3_stream, '流式秒数')]
        if self.a3_probe.get():
            argv.append('--probe')
        if self.a3_entry.get():
            argv.append('--entry-test')
        expect = self.a3_expect.get().strip()
        if expect:
            argv += ['--expect', expect]
        if send:
            argv.append('--send')
        return argv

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
