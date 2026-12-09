"""Gemini: transcription / OCR / language detection / structured extraction. Language only, never math."""
import json
import os
import time

from google import genai
from google.genai import types

_clients = {}

SCHEMA_HINT = {
    "transcript": "verbatim text of the message (for voice: speech-to-text; for photo: OCR of the handwritten list)",
    "language": "one of: urdu | english | roman_urdu | mixed",
    "intent": "one of: new_order | edit_order | answer | complaint | price_dispute | question | greeting | other",
    "repeat_last_order": "true if customer asks for the same as last time / the usual for the WHOLE order",
    "items": [{
        "item": "item word as the customer said it (e.g. chawal, anday, doodh)",
        "item_en": "short English generic name (e.g. rice, eggs, milk, sugar)",
        "quantity": "number or null",
        "quantity_raw": "quantity words exactly as said (e.g. '2', 'dedh', 'aik', 'do') or null",
        "unit": "unit as said, normalised to english if obvious (kg, g, paao, dozen, pack, piece) or null if NOT said",
        "brand": "brand if said, else null",
        "refers_to_last_order": "true if they say the same one as last time for THIS item (e.g. 'wohi doodh jo pichli baar liya tha')",
        "confidence": "0..1 how sure you are about this line"
    }],
    "edits": [{
        "action": "remove | set_quantity | add | change_delivery | cancel_order",
        "item": "item word (null for change_delivery)", "item_en": "English generic name or null",
        "quantity": "number or null", "quantity_raw": "words or null", "unit": "unit or null",
        "delivery": "today | tomorrow | YYYY-MM-DD | null"
    }],
    "payment": "credit if they ask for udhaar/credit/khata, cash if they say cash, else null",
    "credit_amount": "rupee amount if they ask for an amount on credit without listing items, else null",
    "answer": "if intent=answer: 'yes' | 'no' | a number | an option text, else null",
    "summary": "one-line English summary"
}

PROMPT = """You are the language layer of a kiryana (grocery) shop WhatsApp order bot in Pakistan.
Messages can be Urdu (script), English, Roman Urdu or mixed. Extract ONLY what the customer said; never invent
quantities, units or brands. Do NOT compute prices or totals. Keep local quantity words in quantity_raw
(e.g. 'dedh', 'paao', 'darjan') and put the unit word in unit. Numbers words in Urdu (aik, do, teen...) may be
converted into the quantity field.
If unit is not stated, unit MUST be null (e.g. '2 anday' -> quantity 2, unit null).
Use intent=edit_order when the customer changes an order that is already confirmed (remove item, change quantity,
change delivery day). Use intent=answer when replying to the bot's pending question.
A message that just lists items to buy is a NEW order (intent=new_order, put them in items) even if a confirmed
order exists; use edit_order only when they clearly change that existing order (remove / make it X / instead / also add to my order).
Complaints about quality/delivery -> complaint. Disputes about a price or bill amount -> price_dispute. General questions not about placing/editing an order -> question.

If a voice note has no clear speech, or a photo has no readable shopping list, return items [] and intent "other"
with transcript "" - NEVER guess items. Item words not in the shop list must still be returned as said (do not map
them to a shop item).
Shop item words (for spelling help only): {vocab}
Conversation context: {context}

Return JSON ONLY with this shape:
{schema}
"""


def _client(key):
    if key not in _clients:
        _clients[key] = genai.Client(api_key=key)
    return _clients[key]


def _keys():
    ks = [os.environ.get("GEMINI_API_KEY"), os.environ.get("GEMINI_BACKUP")]
    return [k for k in ks if k]


def model_name():
    return os.environ.get("GEMINI_MODEL", "gemini-2.5-flash-lite")


def extract(text=None, media=None, mime=None, vocab="", context=""):
    """Returns (parsed_json, meta{tokens_in,tokens_out,ms,model})."""
    prompt = PROMPT.format(vocab=vocab, context=context or "none",
                           schema=json.dumps(SCHEMA_HINT, ensure_ascii=False, indent=1))
    parts = [prompt]
    if media is not None:
        parts.append(types.Part.from_bytes(data=media, mime_type=mime))
        parts.append("The attached file is the customer's message (voice note or photo of a handwritten list).")
    if text:
        parts.append("Customer message: " + text)
    cfg = types.GenerateContentConfig(response_mime_type="application/json", temperature=0)
    errs = []
    for key in [k for k in _keys() for _ in (0, 1)]:  # each key tried twice
        try:
            t0 = time.time()
            r = _client(key).models.generate_content(model=model_name(), contents=parts, config=cfg)
            ms = int((time.time() - t0) * 1000)
            um = r.usage_metadata
            meta = {"tokens_in": getattr(um, "prompt_token_count", 0) or 0,
                    "tokens_out": getattr(um, "candidates_token_count", 0) or 0,
                    "ms": ms, "model": model_name()}
            data = json.loads(r.text)
            if isinstance(data, list):
                data = data[0] if data else {}
            return data, meta
        except Exception as e:  # retry, then backup key
            errs.append(str(e)[:300])
            time.sleep(0.6)
    raise RuntimeError("Gemini call failed: " + " | ".join(errs))
