"""DeskCam: a sharp desk camera for people and AI assistants, with phone-free Wi-Fi
streaming from DJI Osmo Action cameras controlled over Bluetooth.

Modules:
    deskcam.server       the app: live view, captures, face mask, tray, HTTP API
    deskcam.dji          DJI Osmo Bluetooth LE control (usable on its own)
    deskcam.config       every setting, stored in settings.json
    deskcam.credentials  Wi-Fi password in the OS credential store
    deskcam.control      the `deskcam` command
"""
__version__ = "0.1.0"
