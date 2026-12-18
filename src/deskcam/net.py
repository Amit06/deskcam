"""Network helpers shared by the app and camera_dji (no heavy imports)."""
import socket


def lan_ip():
    """This PC's address on the local network (the one a camera on the same Wi-Fi can reach)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # UDP connect sends nothing; it only picks the outgoing interface
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def rtmp_url(cfg):
    w = cfg["wifi_stream"]
    host = w.get("advertise_host") or lan_ip()
    return f"rtmp://{host}:{w['rtmp_port']}/{w['rtmp_path']}"


def rtmp_listen_url(cfg):
    w = cfg["wifi_stream"]
    return f"rtmp://0.0.0.0:{w['rtmp_port']}/{w['rtmp_path']}"
