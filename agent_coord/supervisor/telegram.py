"""Send a plain-text Telegram message through the Bot API (urllib). Never raises, never logs the token."""
import json
import sys
import urllib.error
import urllib.request

API = "https://api.telegram.org/bot{token}/sendMessage"
MAX = 4000


def send(token, chat_id, text, opener=urllib.request.urlopen, timeout=10):
    if not token or not chat_id:
        return False
    try:
        body = json.dumps({"chat_id": chat_id, "text": str(text)[:MAX], "disable_web_page_preview": True},
                          ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(API.format(token=token), data=body,
                                     headers={"Content-Type": "application/json"})
        with opener(req, timeout=timeout) as resp:
            data = json.loads(resp.read() or b"{}")
        return isinstance(data, dict) and bool(data.get("ok"))
    except Exception as e:  # noqa: BLE001 - alert sender must never raise into the supervisor loop
        print(f"agent-coord supervisor: telegram send failed ({type(e).__name__})", file=sys.stderr)
        return False
