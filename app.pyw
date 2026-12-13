#!/usr/bin/env python3
"""LX3 视频写入器 —— 把任意视频变成 DMC-LX3 "自己拍的" MOV+JPG，写进 SD 卡。

拖入视频 -> 选卡 -> 点"写入"。
"""
import os
import queue
import sys
import threading
import tkinter as tk
import traceback
from tkinter import ttk, filedialog, messagebox

try:
    from tkinterdnd2 import TkinterDnD, DND_FILES
    HAS_DND = True
except Exception:
    HAS_DND = False

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import core

VIDEO_EXT = ('.mp4', '.mov', '.avi', '.mkv', '.m4v', '.wmv', '.flv', '.webm',
             '.mpg', '.mpeg', '.ts', '.mts', '.m2ts', '.3gp', '.ogv')


class App:
    def __init__(self):
        self.root = TkinterDnD.Tk() if HAS_DND else tk.Tk()
        self.root.title('LX3 视频写入器')
        self.root.geometry('720x560')
        self.root.minsize(640, 500)

        self.queue = []
        self.cards = []
        self.running = False
        self.cancel_flag = False
        self.msgq = queue.Queue()

        self._build_ui()
        self.refresh_cards()
        self.root.after(100, self._drain)

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        pad = {'padx': 12, 'pady': 6}

        title = ttk.Label(self.root, text='把视频拖进来，一键写成松下 LX3 拍的片子',
                          font=('Microsoft YaHei UI', 12, 'bold'))
        title.pack(anchor='w', **pad)

        self.drop = tk.Label(self.root, text='把视频文件拖到这里\n（或点击选择文件）',
                             relief='groove', bd=2, height=5,
                             font=('Microsoft YaHei UI', 11), bg='#f5f5f5', fg='#555')
        self.drop.pack(fill='x', **pad)
        self.drop.bind('<Button-1>', lambda e: self.pick_file())
        if HAS_DND:
            self.drop.drop_target_register(DND_FILES)
            self.drop.dnd_bind('<<Drop>>', self.on_drop)

        self.file_label = ttk.Label(self.root, text='未选择文件', foreground='#666')
        self.file_label.pack(anchor='w', padx=14)

        row = ttk.Frame(self.root)
        row.pack(fill='x', **pad)
        ttk.Label(row, text='相机卡：').pack(side='left')
        self.card_box = ttk.Combobox(row, state='readonly', width=42)
        self.card_box.pack(side='left', padx=6)
        ttk.Button(row, text='刷新', width=6, command=self.refresh_cards).pack(side='left')

        row2 = ttk.Frame(self.root)
        row2.pack(fill='x', **pad)
        ttk.Label(row2, text='画质：').pack(side='left')
        self.quality = ttk.Combobox(row2, state='readonly', width=8,
                                    values=['高', '标准', '压缩'])
        self.quality.set('标准')
        self.quality.pack(side='left', padx=6)
        ttk.Label(row2, text='缩略图亮度：').pack(side='left', padx=(18, 0))
        self.gain = tk.DoubleVar(value=1.1)
        ttk.Scale(row2, from_=1.0, to=2.0, variable=self.gain, length=140,
                  command=lambda v: self.gain_label.config(text=f'{float(v):.2f}x')).pack(side='left')
        self.gain_label = ttk.Label(row2, text='1.10x')
        self.gain_label.pack(side='left', padx=4)

        btns = ttk.Frame(self.root)
        btns.pack(fill='x', **pad)
        self.go = ttk.Button(btns, text='写入相机卡', command=self.start)
        self.go.pack(side='left')
        self.stop = ttk.Button(btns, text='取消', command=self.request_cancel, state='disabled')
        self.stop.pack(side='left', padx=8)

        self.pb = ttk.Progressbar(self.root, maximum=100)
        self.pb.pack(fill='x', **pad)

        self.log = tk.Text(self.root, height=10, wrap='word', font=('Consolas', 9))
        self.log.pack(fill='both', expand=True, **pad)
        self.log.configure(state='disabled')

        self.status = ttk.Label(self.root, text='就绪', foreground='#444')
        self.status.pack(anchor='w', padx=12, pady=(0, 8))

    # -------------------------------------------------------------- helpers
    def logline(self, text):
        self.log.configure(state='normal')
        self.log.insert('end', text + '\n')
        self.log.see('end')
        self.log.configure(state='disabled')

    def pick_file(self):
        paths = filedialog.askopenfilenames(
            title='选择视频',
            filetypes=[('视频', ' '.join('*' + e for e in VIDEO_EXT)), ('所有文件', '*.*')])
        if paths:
            self.add_files(list(paths))

    def on_drop(self, event):
        try:
            paths = list(self.root.tk.splitlist(event.data))
        except Exception:
            paths = [event.data]
        self.add_files(paths)

    def add_files(self, paths):
        added = [p for p in paths if p.lower().endswith(VIDEO_EXT)]
        if not added:
            self.logline('不是视频文件：' + '，'.join(os.path.basename(p) for p in paths))
            return
        self.queue = added
        names = '、'.join(os.path.basename(p) for p in added)
        self.file_label.config(text=f'已选择 {len(added)} 个：{names}')
        self.logline(f'已选择：{names}')

    def refresh_cards(self):
        self.cards = core.find_cards()
        labels = [f"{c['root']}  {c['name']}  （{c['count']} 个文件）" for c in self.cards]
        self.card_box['values'] = labels
        if labels:
            self.card_box.current(0)
            self.logline(f'找到 {len(labels)} 张相机卡')
        else:
            self.card_box.set('')
            self.logline('没找到相机卡（需要 DCIM\\xxx_PANA 目录）')

    # ------------------------------------------------------------- running
    def start(self):
        if self.running:
            return
        if not self.queue:
            messagebox.showinfo('提示', '先把视频拖进来')
            return
        idx = self.card_box.current()
        if idx < 0 or idx >= len(self.cards):
            messagebox.showwarning('提示', '没有找到相机卡，插好卡点"刷新"')
            return
        self.running = True
        self.cancel_flag = False
        self.go.configure(state='disabled')
        self.stop.configure(state='normal')
        self.pb['value'] = 0
        quality = core.QUALITY[self.quality.get()]
        gain = float(self.gain.get())
        threading.Thread(target=self.worker,
                         args=(list(self.queue), self.cards[idx], quality, gain),
                         daemon=True).start()

    def request_cancel(self):
        self.cancel_flag = True
        self.status.config(text='正在取消…')

    def worker(self, files, card, quality, gain):
        try:
            for i, video in enumerate(files, 1):
                if self.cancel_flag:
                    break
                self.msgq.put(('log', f'—— [{i}/{len(files)}] {os.path.basename(video)}'))
                core.convert(
                    video, card['folder'],
                    quality=quality,
                    progress=lambda m, p=None: self.msgq.put(('prog', (m, p))),
                    cancel=lambda: self.cancel_flag,
                    gain=gain,
                )
            self.msgq.put(('done', None))
        except Exception as exc:
            self.msgq.put(('error', f'{exc}\n{traceback.format_exc(limit=2)}'))

    def _drain(self):
        try:
            while True:
                kind, payload = self.msgq.get_nowait()
                if kind == 'log':
                    self.logline(payload)
                elif kind == 'prog':
                    msg, pct = payload
                    self.status.config(text=msg)
                    if pct is not None:
                        self.pb['value'] = pct * 100
                elif kind == 'done':
                    self.running = False
                    self.go.configure(state='normal')
                    self.stop.configure(state='disabled')
                    self.pb['value'] = 100
                    self.status.config(text='完成，可以拔卡了（记得先在系统里安全弹出）')
                    self.logline('写入完成。把卡插回相机，播放模式里就能看到。')
                    self.refresh_cards()
                elif kind == 'error':
                    self.running = False
                    self.go.configure(state='normal')
                    self.stop.configure(state='disabled')
                    self.status.config(text='出错')
                    self.logline(payload)
                    messagebox.showerror('出错', str(payload).split('\n')[0])
        except queue.Empty:
            pass
        self.root.after(120, self._drain)


if __name__ == '__main__':
    App().root.mainloop()
