"""Mock PayPay backend used when PAYPAY_MOCK=1 or paypaython is unavailable."""
import uuid
import time

_links: dict = {}
_links_by_order: dict = {}
_links_by_key: dict = {}


def create_link(amount: int, order_id: str | None = None, payment_id: str | None = None, idempotency_key: str | None = None) -> dict:
    key = idempotency_key or order_id
    if key and key in _links_by_key:
        rec = _links_by_key[key]
        return {
            "link": rec["link"],
            "paypay_order_id": rec["paypay_order_id"],
            "chat_room_id": rec["chat_room_id"],
        }
    if order_id and order_id in _links_by_order:
        existing_id = _links_by_order[order_id]
        info = _links.get(existing_id)
        if info:
            return {
                "link": f"https://pay.paypay.ne.jp/mock/{existing_id}",
                "paypay_order_id": existing_id,
                "chat_room_id": info["chat_room_id"],
            }
    paypay_order_id = str(uuid.uuid4())
    chat_room_id = str(uuid.uuid4())
    link = f"https://pay.paypay.ne.jp/mock/{paypay_order_id}"
    _links[paypay_order_id] = {
        "amount": amount,
        "status": "PENDING",
        "created_at": time.time(),
        "chat_room_id": chat_room_id,
    }
    if order_id:
        _links_by_order[order_id] = paypay_order_id
    if key:
        _links_by_key[key] = {
            "link": link,
            "paypay_order_id": paypay_order_id,
            "chat_room_id": chat_room_id,
        }
    return {
        "link": link,
        "paypay_order_id": paypay_order_id,
        "chat_room_id": chat_room_id,
    }


def check_status(paypay_order_id: str) -> str:
    info = _links.get(paypay_order_id)
    if not info:
        return "unknown"
    return info["status"]


def set_status(paypay_order_id: str, status: str) -> None:
    if paypay_order_id in _links:
        _links[paypay_order_id]["status"] = status


def cancel(paypay_order_id: str) -> bool:
    if paypay_order_id in _links:
        _links[paypay_order_id]["status"] = "CANCELED"
        return True
    return False
