"""#482: the conversation-quality guard for people Ava does not know. Pure functions, no database."""

import pytest

from superaide.reception import quality as q

BANNED_IN_TEMPLATES = ("away", "busy", "travelling", "asleep", "seen", "read it", "will reply", "soon")


@pytest.mark.parametrize(
    "text",
    [
        "I don't keep memories of past conversations.",
        "Sorry, I do not have any memory of earlier chats.",
        "I can't remember our previous conversation.",
        "I have no memories, so please repeat it.",
    ],
)
def test_memory_denial_is_replaced_when_the_chat_has_history(text):
    reply, why = q.guard(text, said="did you forget me?", earlier=["Hello!"], has_history=True)
    assert why == "memory_denial" and not q.denies_memory(reply)
    assert "chat" in reply


def test_memory_denial_in_a_first_message_is_left_alone():
    assert q.guard("I don't keep memories.", said="hi", earlier=[], has_history=False)[1] is None


def test_ordinary_sentences_are_not_memory_denials():
    assert not q.denies_memory("I can't share that, but I can take a message.")
    assert not q.denies_memory("I don't have that information.")


def test_word_for_word_repeat_is_replaced_and_the_replacement_never_repeats():
    refusal = "I can't share that, but I can take a message."
    sent = [refusal]
    seen = set()
    for _ in range(3):
        reply, why = q.guard(refusal, said="whom do you work for?", earlier=sent[::-1], has_history=True)
        assert why == "repeat" and reply != refusal
        assert reply not in seen
        seen.add(reply)
        sent.append(reply)


def test_the_same_refusal_in_other_words_is_a_repeat():
    a = "I can't share that information, but I can take a message for them."
    b = "I'm not able to share that information, but I can take a message for them."
    assert q.repeats(b, [a])
    assert not q.repeats("Thanks, Meera. What is it about?", [a])


def test_confused_person_gets_a_repair_not_a_pitch():
    refusal = "I can't share that."
    reply, why = q.guard(refusal, said="hello?? are you still there", earlier=[refusal], has_history=True)
    assert why == "repeat" and ("still here" in reply or "I'm here" in reply)


def test_a_fresh_reply_passes_through_unchanged():
    assert q.guard("Thanks Meera, noted.", said="I'm Meera", earlier=["Hi"], has_history=True) == (
        "Thanks Meera, noted.",
        None,
    )


@pytest.mark.parametrize("text", ["thanks", "Thank you so much!", "ok thanks", "that's all", "bye", "Great, thanks."])
def test_closings(text):
    assert q.is_closing(text)


@pytest.mark.parametrize("text", ["thanks, but can you also tell them about Friday", "ok so when is he free", "hi"])
def test_a_new_request_reopens_the_conversation(text):
    assert not q.is_closing(text)


def test_goodbyes_do_not_repeat_and_say_nothing_private():
    sent: list[str] = []
    for _ in range(3):
        g = q.goodbye(earlier=sent, message_taken=True)
        assert g not in sent
        sent.append(g)
    for text in (*q.REPAIRS, *q.OWN_WORDS, *q.GOODBYES, *q.GOODBYES_NO_MESSAGE):
        low = text.lower()
        assert not any(w in low for w in BANNED_IN_TEMPLATES[:5]), text


def test_the_guard_never_reads_identity():
    """Redteam: the guard's signature has no sender, trust or owner, so a claimed name cannot change it."""
    import inspect

    assert set(inspect.signature(q.guard).parameters) == {"reply", "said", "earlier", "has_history"}
