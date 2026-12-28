"""Workspace Voice: one window at a time, the new one where it can open and else the classic one."""

import sys
import tkinter as tk
from tkinter import messagebox

import agent_voice
import classic
from diagnostics import LOG, configure_logging, install_hooks, log_exception
from voice import device_label
import window


def main():
    if not agent_voice.open_app(keep_agent=agent_voice.KEEP_AGENT in sys.argv):
        agent_voice.show_window()
        return
    try:
        open_window()
    finally:
        agent_voice.close_app()


def open_window():
    logging_available = configure_logging()
    if logging_available:
        LOG.info("Workspace Voice opened")
    install_hooks()
    try:
        import sounddevice as sd
        import websockets.asyncio.client
    except ImportError:
        LOG.warning("Required app dependencies are unavailable")
        show_error("Install requirements.txt with the Python interpreter you use to launch the app.")
        return
    try:
        devices = sd.query_devices()
        defaults = {direction: device_label(sd, None, None, direction) for direction in ("input", "output")}
        opened = devices, sd.query_hostapis(), defaults, logging_available
        if not ("--classic" not in sys.argv and window.available() and new_window(opened)):
            classic.run(*opened)
    except sd.PortAudioError:
        LOG.warning("Windows audio device enumeration failed")
        show_error("Windows audio devices could not be listed.")


def new_window(opened):
    """Run the new window until it is closed. False if it failed to start, so the classic one should open."""
    try:
        window.run(*opened)
    except window.StartFailed as error:
        log_exception("New window", error.__cause__ or error)
        return False
    return True


def show_error(message):
    root = tk.Tk()
    root.withdraw()
    messagebox.showerror("Workspace Voice", message)
    root.destroy()


if __name__ == "__main__":
    main()
