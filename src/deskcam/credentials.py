"""Wi-Fi password storage in the OS credential store (never in files or logs).

On Windows that is Credential Manager. The password is typed by the user in a small dialog
(ask_and_store) and saved under service "deskcam-wifi", username = the Wi-Fi network name.
Remove it with `python -m deskcam.credentials forget "<network>"` or from Credential Manager.
"""
import keyring

SERVICE = "deskcam-wifi"


def get(ssid):
    return keyring.get_password(SERVICE, ssid) if ssid else None


def has(ssid):
    return bool(get(ssid))


def forget(ssid):
    try:
        keyring.delete_password(SERVICE, ssid)
    except keyring.errors.PasswordDeleteError:
        pass


def ask_and_store(ssid):
    """Show a small password dialog on this PC; store what the user types. Returns True if saved."""
    import tkinter as tk
    from tkinter import simpledialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    pw = simpledialog.askstring(
        "DeskCam: Wi-Fi password",
        f"Password for the Wi-Fi network \"{ssid}\".\n\n"
        "The DJI camera joins this network to stream to DeskCam.\n"
        "It is stored in Windows Credential Manager, not in any file.",
        show="•", parent=root)
    root.destroy()
    if not pw:
        return False
    keyring.set_password(SERVICE, ssid, pw)
    return True


def ask_in_separate_process(ssid, timeout=300):
    """Run the dialog in its own process. Tk and the Windows Bluetooth (WinRT) stack must not
    share a thread: doing so crashed DeskCam. Returns True if a password is now stored."""
    import subprocess
    import sys
    exe = sys.executable
    if exe.lower().endswith("python.exe"):
        exe = exe[:-10] + "pythonw.exe"  # no console window
    try:
        subprocess.run([exe, "-m", "deskcam.credentials", "ask", ssid], timeout=timeout)
    except subprocess.TimeoutExpired:
        return False
    return has(ssid)


if __name__ == "__main__":
    import sys
    if len(sys.argv) == 3 and sys.argv[1] == "ask":
        sys.exit(0 if ask_and_store(sys.argv[2]) else 1)
    if len(sys.argv) == 3 and sys.argv[1] == "forget":
        forget(sys.argv[2])
        sys.exit(0)
    print("usage: python -m deskcam.credentials ask|forget <wifi name>")
