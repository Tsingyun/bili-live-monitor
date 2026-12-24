"""图形化卸载向导：允许用户选择是否保留配置、直播历史与日志。双击快捷方式运行，无命令行窗口。"""
import os
import sys
import threading
import tkinter as tk
from tkinter import ttk, messagebox

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def main():
    root = tk.Tk()
    root.title("卸载 B站直播监控助手")
    root.geometry("540x390")
    root.resizable(False, False)
    try:
        ctypes = __import__("ctypes")
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

    tk.Label(root, text="卸载 B站直播监控助手", font=("Microsoft YaHei UI", 16, "bold")).pack(pady=(20, 8))
    tk.Label(
        root,
        text="卸载将停止后台监控、移除登录自启任务和桌面快捷方式。\n请选择是否保留你的配置、直播历史数据库和日志：",
        font=("Microsoft YaHei UI", 10), justify="center",
    ).pack(pady=(0, 12))

    choice = tk.IntVar(value=1)
    tk.Radiobutton(
        root, variable=choice, value=1, font=("Microsoft YaHei UI", 11),
        text="保留配置与历史（推荐）\n仅移除程序代码，保留 config.json、data 数据库和 logs 日志，方便日后重装恢复",
        justify="left", wraplength=480, anchor="w",
    ).pack(fill="x", padx=28, pady=6)
    tk.Radiobutton(
        root, variable=choice, value=2, font=("Microsoft YaHei UI", 11),
        text="彻底删除全部数据\n连同配置、历史记录、日志及凭据管理器中的 Bark 密钥一起删除（不可恢复）",
        justify="left", wraplength=480, anchor="w",
    ).pack(fill="x", padx=28, pady=6)

    status_lbl = tk.Label(root, text="", font=("Microsoft YaHei UI", 10), fg="#2563eb")
    status_lbl.pack(pady=8)

    def _uninstall(keep: bool):
        status_lbl.config(text="正在卸载，请稍候…")
        try:
            import manage
            manage.uninstall(keep_data=keep)
            root.after(600, root.destroy)
        except Exception as e:
            messagebox.showerror("卸载异常", str(e))
            status_lbl.config(text="卸载出现异常，请查看日志")

    def _start():
        keep = (choice.get() == 1)
        if not keep and not messagebox.askyesno("确认彻底删除", "确定要永久删除所有配置、直播历史和日志吗？此操作不可恢复！"):
            return
        threading.Thread(target=_uninstall, args=(keep,), daemon=True).start()

    tk.Button(root, text="开始卸载", font=("Microsoft YaHei UI", 11, "bold"), bg="#2563eb", fg="white",
              width=16, height=1, command=_start).pack(pady=4)
    root.mainloop()


if __name__ == "__main__":
    main()
