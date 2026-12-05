from spike1a import plivo_xml

HEADER = '<?xml version="1.0" encoding="UTF-8"?>'


def test_stream_has_every_attribute_explicit():
    xml = plivo_xml.stream("wss://h.example/ws/abc", "https://h.example/plivo/stream-status")
    assert xml == (
        HEADER + "<Response>"
        '<Stream bidirectional="true" keepCallAlive="true" audioTrack="inbound" '
        'contentType="audio/x-mulaw;rate=8000" streamTimeout="1800" '
        'statusCallbackUrl="https://h.example/plivo/stream-status" statusCallbackMethod="POST">'
        "wss://h.example/ws/abc</Stream></Response>"
    )


def test_stream_with_redirect_appends_redirect_after_stream():
    xml = plivo_xml.stream("wss://h/ws/1", "https://h/s", redirect_url="https://h/plivo/after-stream")
    assert xml.endswith('</Stream><Redirect method="POST">https://h/plivo/after-stream</Redirect></Response>')


def test_urls_with_query_strings_are_escaped():
    xml = plivo_xml.stream("wss://h/ws/1?a=1&b=2", "https://h/s?x=1&y=2")
    assert "wss://h/ws/1?a=1&amp;b=2</Stream>" in xml
    assert 'statusCallbackUrl="https://h/s?x=1&amp;y=2"' in xml


def test_speak_and_dial():
    assert plivo_xml.speak("A & B") == HEADER + "<Response><Speak>A &amp; B</Speak><Hangup/></Response>"
    assert plivo_xml.dial("+919000000083", "+919000000081") == (
        HEADER + '<Response><Dial callerId="919000000081"><Number>919000000083</Number></Dial></Response>'
    )
