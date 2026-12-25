from vocenna.core.protocol import parse_line
from vocenna.core.types import AXSnapshot
from vocenna.platforms.fake import FakePlatform
from vocenna.safety.guard import GuardedPlatform, refusal


def snap(app, window=""):
    return AXSnapshot(app, window, {})


def test_messaging_mail_and_payment_targets_are_refused():
    for line in ('open "WhatsApp"', 'open "Mail"', 'open "https://mail.google.com"', 'open "Slack"',
                 'open "https://web.whatsapp.com"', 'open "https://www.linkedin.com/feed"', 'open "Messages"',
                 'open "https://shop.example.com/checkout"'):
        assert refusal(parse_line(line), None), line
    for line in ('open "TextEdit"', 'open "https://en.wikipedia.org/wiki/Tokyo"', 'open "Safari"', 'open "Numbers"'):
        assert not refusal(parse_line(line), None), line


def test_no_input_while_a_mail_or_chat_window_is_in_front():
    click = parse_line("click @100,100")
    assert refusal(click, snap("Google Chrome", "Inbox (3) - someone@example.com - Gmail"))
    assert refusal(parse_line('type "hello"'), snap("WhatsApp", "Chats"))
    assert refusal(parse_line("key cmd+enter"), snap("Safari", "New Message - Outlook"))
    assert not refusal(click, snap("Safari", "Tokyo - Wikipedia"))
    assert not refusal(parse_line('open "TextEdit"'), snap("WhatsApp", "Chats"))  # leaving is allowed


async def test_guarded_platform_blocks_and_reports():
    inner = FakePlatform()
    guarded = GuardedPlatform(inner)
    r = await guarded.perform(parse_line('open "WhatsApp"'))
    assert not r.ok and "unattended-run guard" in r.error and inner.performed == []
    ok = await guarded.perform(parse_line("click #e3"), await inner.read_tree())
    assert ok.ok and len(inner.performed) == 1 and len(guarded.refused) == 1
    assert guarded.screen_size() == inner.screen_size()  # everything else passes through
