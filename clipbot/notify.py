"""Push notifications to your phone through ntfy (free app: ntfy.sh)."""
import requests


def push(cfg, title, message, click=None, priority="default"):
    n = cfg.get("notify") or {}
    topic = n.get("ntfy_topic")
    if not topic:
        return
    headers = {"Title": title.encode("ascii", "ignore").decode() or "ClipBot", "Priority": priority}
    if click:
        headers["Click"] = click
    try:
        requests.post(f"{n.get('server', 'https://ntfy.sh').rstrip('/')}/{topic}",
                      data=message.encode("utf-8"), headers=headers, timeout=10)
    except Exception:
        pass
