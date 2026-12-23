from tezdive.live.clauses import ClauseCutter, needs_context, tidy


def spoken(text):
    """Feed the text word by word, as a streaming recogniser would finalise it."""
    cutter, out, sofar = ClauseCutter(), [], ""
    for word in text.split(" "):
        sofar += ("" if not sofar else " ") + word
        out.append(cutter.feed(sofar))
    return cutter, out, sofar


def test_first_step_is_ready_as_soon_as_the_next_one_starts():
    cutter, out, sofar = spoken("Open Chrome and then open Gmail")
    # "Open Chrome" is handed out when "open" (the word after "and then") is final
    assert out == [[], [], [], [], ["Open Chrome"], []]
    assert cutter.finish(sofar) == ["open Gmail"]


def test_three_steps_with_politeness_and_punctuation():
    cutter, out, sofar = spoken("Yes, can you open Chrome and also open my Gmail and send a mail to Ana.")
    steps = [s for batch in out for s in batch] + cutter.finish(sofar)
    assert steps == ["open Chrome", "open my Gmail", "send a mail to Ana"]


def test_an_and_inside_one_command_is_not_a_cut():
    cutter, out, sofar = spoken("type bread and butter")
    assert all(not b for b in out)
    assert cutter.finish(sofar) == ["type bread and butter"]
    cutter, out, sofar = spoken("search for cats and dogs")
    assert all(not b for b in out) and cutter.finish(sofar) == ["search for cats and dogs"]


def test_sentence_ends_cut_too():
    cutter, out, sofar = spoken("Open Safari. Go to example.com")
    assert [s for b in out for s in b] == ["Open Safari"]
    assert cutter.finish(sofar) == ["Go to example.com"]


def test_a_greeting_alone_is_not_a_step():
    cutter, out, sofar = spoken("Hi. Open Slack and then type hello")
    assert [s for b in out for s in b] == ["Open Slack"]
    assert cutter.finish(sofar) == ["type hello"]


def test_nothing_is_cut_until_the_separator_is_followed_by_a_word():
    cutter = ClauseCutter()
    assert cutter.feed("Open Chrome and then") == []
    assert cutter.feed("Open Chrome and then ") == []
    assert cutter.feed("Open Chrome and then o") == ["Open Chrome"]
    assert cutter.feed("Open Chrome and then open Gmail") == []  # each step only once
    assert cutter.started


def test_single_request_passes_through_whole():
    cutter, out, sofar = spoken("make the selected text bold")
    assert all(not b for b in out) and not cutter.started
    assert cutter.finish(sofar) == ["make the selected text bold"]


def test_tidy_and_context():
    assert tidy(" and then open Gmail.") == "open Gmail"
    assert tidy("Hey, could you please scroll down") == "scroll down"
    assert needs_context("send it to him") and not needs_context("open Gmail")


def test_fillers_are_removed():
    from tezdive.live.clauses import strip_fillers

    assert strip_fillers("Uh, can you please switch profile, uh, to Ana?") == "can you please switch profile, to Ana?"
    assert strip_fillers("Hey, uh, open Gmail and um go to YouTube") == "Hey, open Gmail and go to YouTube"
    assert strip_fillers("open the umbrella app") == "open the umbrella app"  # only whole words
    assert tidy("Uh, cool, and then, um, open Slack.") == "cool, and then, open Slack"


def test_the_end_of_an_utterance_can_hold_several_steps():
    cutter, out, sofar = spoken("type hello and then select all and make it bold")
    assert [s for b in out for s in b] == ["type hello", "select all"]  # cut as each next step starts
    assert cutter.finish(sofar) == ["make it bold"]
    cutter = ClauseCutter()  # heard only as a whole, e.g. from a recogniser without partials
    assert cutter.finish("open Chrome and then open Gmail and send a note") == [
        "open Chrome", "open Gmail", "send a note"]


def test_rewritten_punctuation_does_not_shift_the_cut():
    # The recogniser first sends "Open Chrome and then open Gmail", then rewrites the start.
    cutter = ClauseCutter()
    assert cutter.feed("open chrome and then open") == ["open chrome"]
    assert cutter.feed("Open Chrome, and then, open Gmail and then send") == ["open Gmail"]
    assert cutter.finish("Open Chrome, and then, open Gmail. And then send a note to Ana.") == ["send a note to Ana"]


def test_take_and_do_count_as_commands():
    cutter = ClauseCutter()
    assert cutter.finish("open Gmail and take a screenshot and do a search for Uber") == [
        "open Gmail", "take a screenshot", "do a search for Uber"]



def test_the_rest_can_be_taken_without_waiting_for_the_next_step():
    cutter = ClauseCutter()
    assert cutter.feed("Open Gmail on Chrome") == []
    assert cutter.pending("Open Gmail on Chrome") == "Open Gmail on Chrome"
    assert cutter.take_pending("Open Gmail on Chrome") == "Open Gmail on Chrome"
    # the speaker carries on: only what is new becomes the next step, the first is not repeated
    assert cutter.feed("Open Gmail on Chrome and then search for the Uber email and") == []
    assert cutter.finish("Open Gmail on Chrome and then search for the Uber email") == ["search for the Uber email"]
    assert cutter.given == ["Open Gmail on Chrome", "search for the Uber email"]


def test_an_open_is_found_in_unsettled_text_as_soon_as_it_has_ended():
    def known(clause):
        return clause.lower() in ("open gmail on chrome", "open gmail", "open chrome")

    cutter = ClauseCutter()
    assert cutter.open_clause("Open Gmail on Chrome", known) is None  # nothing follows yet
    assert cutter.open_clause("Open Gmail,", known) is None
    assert cutter.open_clause("Open Gmail on Chrome and", known) == ("Open Gmail on Chrome", 4)
    assert cutter.open_clause("Open Gmail, and then search", known) == ("Open Gmail", 2)
    assert cutter.open_clause("Okay. Open Chrome, start", known) == ("Open Chrome", 3)
    assert cutter.open_clause("open Chrome start YouTube", known) == ("open Chrome", 2)
    assert cutter.open_clause("type open Chrome, start", known) is None
    assert cutter.open_clause("Open the door, start", known) is None
    cutter.take_words("Open Gmail on Chrome", 4)
    assert cutter.open_clause("Open Gmail on Chrome and then search for", known) is None
    assert cutter.finish("Open Gmail on Chrome and then search for the Uber email") == ["search for the Uber email"]


def test_text_to_be_typed_is_not_cut_at_an_and():
    cutter = ClauseCutter()
    assert cutter.finish("type open the door and go home") == ["type open the door and go home"]
    cutter = ClauseCutter()
    assert cutter.finish("type hello and press enter") == ["type hello", "press enter"]


def test_a_full_stop_after_a_fragment_does_not_make_it_a_step():
    # From the spoken eval: the recogniser wrote "In Safari. Open the Wikipedia article ..."
    cutter = ClauseCutter()
    assert cutter.finish("In Safari. Open the Wikipedia article about Alan Turing and tell me the year he was born.") == [
        "In Safari. Open the Wikipedia article about Alan Turing", "tell me the year he was born"]
    cutter = ClauseCutter()
    assert cutter.finish("Which of the three is the biggest? Going by the numbers you wrote.") == [
        "Which of the three is the biggest? Going by the numbers you wrote"]
    cutter = ClauseCutter()
    assert cutter.finish("Open the report. Then send it to print.") == ["Open the report", "send it to print"]



def test_words_that_change_after_an_early_open_do_not_take_the_next_ones_with_them():
    def known(clause):
        return clause.lower() in ("open chrome", "open chat gpt", "open you tube", "open notes")

    for heard, final, rest in (
        ("open um Chrome, don't", "Open Chrome, don't close the old tab.", "don't close the old tab"),
        ("open Chrome, don't", "Open, um, Chrome, don't close the old tab.", "don't close the old tab"),
        ("open chat GPT, don't", "Open ChatGPT, don't delete the old chat.", "don't delete the old chat"),
        ("open you tube, don't", "Open YouTube, don't close the old tab.", "don't close the old tab"),
        # heard as something else in the end: all of it is handed over, with every "don't"
        ("open Chrome, don't", "Open Crome, don't close the old tab.", "Open Crome, don't close the old tab"),
        ("open Chrome, close", "Don't open Chrome, close the old tab.", "Don't open Chrome, close the old tab"),
    ):
        cutter = ClauseCutter()
        cutter.take_words(*cutter.open_clause(heard, known))
        assert cutter.feed("Open") == [] and cutter.pending("Open") == ""  # it has not settled yet
        assert cutter.finish(final) == [rest], final


def test_two_early_opens_are_both_found_again():
    cutter = ClauseCutter()
    for text in ("open um Chrome, open", "open um Chrome, open Notes and"):
        cutter.take_words(*cutter.open_clause(text, lambda c: c in ("open Chrome", "open Notes")))
    assert cutter.feed("Open Chrome, open Notes and don't") == []
    assert cutter.finish("Open Chrome, open Notes and don't close it.") == ["don't close it"]
