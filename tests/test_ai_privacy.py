"""What the AI question box sends: summary figures only, never phone numbers or transaction IDs."""
import pathlib
import sys

import pandas as pd

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import llm_router  # noqa: E402
from daraja_ai import TransactionAnalyser  # noqa: E402

ROWS = pd.DataFrame([
    {"transaction_id": f"TXSECRET{i}", "timestamp": f"2024-03-0{1 + i % 3} 0{i % 9}:15:00",
     "amount": 1000 * (i + 1), "phone": f"25471234{i:04d}", "tx_type": "PayBill" if i % 2 else "Till"}
    for i in range(12)
])


def test_prompt_has_no_phone_numbers_or_ids(monkeypatch):
    sent = {}

    def capture(prompt, system="", user_key=""):
        sent["prompt"], sent["system"] = prompt, system
        return "ok"
    monkeypatch.setattr(llm_router, "ask", capture)
    a = TransactionAnalyser().load_dataframe(ROWS)
    assert a.ask("What share of volume came through PayBill?") == "ok"
    p = sent["prompt"]
    assert "total_volume_kes" in p and "Fraud signals" in p
    assert "25471234" not in p
    assert "TXSECRET" not in p


def test_app_has_no_key_in_url_or_retired_models():
    src = (pathlib.Path(__file__).resolve().parents[1] / "app.py").read_text()
    for bad in ("?key=", "gemini-1.5", "gemini-2.0", "never sent externally"):
        assert bad not in src
