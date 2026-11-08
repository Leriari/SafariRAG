"""M5: the dev chat simulator drives the same conversation service."""

import re

G1 = "Quote Mara Camp 14 Sep 2026 3 nights 2 adults child 8 savanna tent"


def test_devchat_quote_and_pdf_download(admin_client):
    page = admin_client.get("/dev/chat")
    assert page.status_code == 200 and "Wanjiku" in page.text
    r = admin_client.post("/dev/chat/send", data={"phone": "+254700000002", "text": G1})
    assert r.status_code == 200
    assert "97,500" in r.text and "112,125" in r.text
    link = re.search(r'href="(/dev/media/[^"]+)"', r.text).group(1)
    pdf = admin_client.get(link)
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"


def test_devchat_htmx_partial(admin_client):
    r = admin_client.post(
        "/dev/chat/send",
        data={"phone": "+254700000002", "text": "help"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert "<html" not in r.text and "Quote Mara Camp" in r.text


def test_devchat_unregistered_number(admin_client):
    r = admin_client.post(
        "/dev/chat/send", data={"phone": "+254799999999", "text": "hi"}, follow_redirects=True
    )
    assert "registered. Ask your agency admin" in r.text
