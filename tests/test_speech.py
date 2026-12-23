import pytest

from wrong_number.speech import CLAUSE_PAUSE, Speaker, clauses, sentences, speakable


def test_list_items_and_headings_become_sentences():
    out = speakable("## What I changed\n\n- Skips blank lines\n- Added a test\n\nAll 214 tests pass")
    assert out == "What I changed.\n\nSkips blank lines. Added a test.\n\nAll 214 tests pass."


def test_numbered_items_keep_their_number():
    out = speakable("Options:\n1. Clear the cache\n2. Move old builds")
    assert out == "Options. 1, Clear the cache. 2, Move old builds."


def test_code_blocks_and_links_are_left_to_the_chat():
    out = speakable("Here's the fix:\n\n```python\nx = 1\n```\n\nSee https://example.org/a for more.")
    assert "x = 1" not in out and "https" not in out
    assert "There's some code in the chat." in out and "See a link for more." in out


def test_code_in_several_backticks_on_one_line_is_read_like_other_inline_code():
    assert speakable("```pip install foo``` installs it.\n\nThen restart.") == "pip install foo installs it.\n\nThen restart."
    assert speakable("Run ``make`` or ``` `date` ```, not `make all`.") == "Run make or date, not make all."
    assert speakable("```a``` and ```b```\n\nDone") == "a and b.\n\nDone."
    assert speakable("An odd `` pair") == "An odd pair."


def test_code_blocks_still_end_where_they_should():
    said = "There's some code in the chat.\n\nThen restart."
    assert speakable("```sh title=x\nmake `date`\n```\n\nThen restart.") == said
    assert speakable("````\n```a```\n```\n````\nThen restart.") == said
    assert speakable("~~~ `x`\nmake\n~~~\nThen restart.") == said


def test_symbols_and_abbreviations_are_said_in_words():
    out = speakable("Sigrieti → episode 65, e.g. the new one, about 10% done & OK")
    assert out == "Sigrieti to episode 65, for example the new one, about 10 percent done and okay."


def test_units_and_times_are_said_in_words():
    assert speakable("Only 1.2 GB free, it took 300 s") == "Only 1.2 gigabytes free, it took 300 seconds."
    assert speakable("The arch is 1 m high") == "The arch is 1 metre high."
    assert speakable("Runs at 18:00 and 9:30") == "Runs at 18 hundred and 9 30."
    assert speakable("Builds at 00:00") == "Builds at midnight."


def test_paths_and_code_names_read_as_words():
    assert speakable("The cache in `~/.gradle/caches` is big") == "The cache in home slash gradle slash caches is big."
    assert speakable("See tests/test_load.py") == "See tests slash test load.py."
    assert speakable("Only 1 GB is free on `/`") == "Only 1 gigabyte is free on slash."
    assert speakable("`parse_sections()` now skips them") == "parse sections now skips them."
    assert "the command in the chat" in speakable("Run `journalctl --user -u wrong-number -n 50 --no-pager` and see")


def test_word_slash_word_is_or():
    assert speakable("Read/write it, and/or not") == "Read or write it, and or not."


def test_emoji_are_dropped():
    assert speakable("Sure 👍 I've added it 🎉") == "Sure, I've added it."


def test_small_tables_are_read_row_by_row_and_big_ones_left_out():
    table = "| Model | Size |\n|---|---|\n| small.en | 466 MB |\n| medium.en | 1.5 GB |"
    assert speakable(table) == "small.en, Size 466 megabytes. medium.en, Size 1.5 gigabytes."
    big = "| a | b |\n|---|---|\n" + "| 1 | 2 |\n" * 10
    assert speakable(big) == "There's a table in the chat."


def test_bold_and_italics_lose_their_marks():
    assert speakable("**Summary** of _the_ day") == "Summary of the day."


def test_long_replies_are_cut_at_a_sentence():
    out = speakable("This is one sentence. " * 200)
    assert len(out) < 1600 and out.endswith("This is one sentence. The rest is in the chat.")


def test_sentences_split_at_full_stops_only():
    assert sentences("It took 1.2 hours. Is it done? Yes!") == ["It took 1.2 hours.", "Is it done?", "Yes!"]
    assert sentences("Ask (it's fine.) Then go.") == ["Ask (it's fine.)", "Then go."]


def test_old_piper_voice_names_still_use_piper():
    assert Speaker("en_GB-jenny_dioco-medium").engine == "piper"
    assert Speaker("en_US-lessac-medium").engine == "piper"


def test_kokoro_voices_use_kokoro_or_fall_back_to_piper(monkeypatch):
    from wrong_number import speech

    monkeypatch.setattr(speech, "_kokoro_installed", lambda: True)
    assert Speaker("bf_alice").engine == "kokoro"
    assert Speaker().engine == "kokoro"
    monkeypatch.setattr(speech, "_kokoro_installed", lambda: False)
    s = Speaker("bf_alice")
    assert s.engine == "piper" and s.voice_name == speech.FALLBACK_VOICE


def test_slashes_in_counts_dates_rates_and_na():
    assert speakable("5/10 tests pass") == "5 out of 10 tests pass."
    assert speakable("Due 28/11/2026, or 11/28/2026") == "Due 28 November 2026, or 28 November 2026."
    assert speakable("Open 24/7") == "Open 24 7."
    assert speakable("Owner: N/A") == "Owner: not applicable."
    assert speakable("It copies 50 MB/s at 100 km/h, 300 requests/s") == (
        "It copies 50 megabytes per second at 100 kilometres per hour, 300 requests per second."
    )
    assert speakable("Windows/macOS/Linux") == "Windows or macOS or Linux."


@pytest.mark.parametrize("written, said", [
    ("Fri 25/12", "Friday 25th of December."),
    ("Closed Friday, 25/12 and Sat 26/12.", "Closed Friday, 25th of December and Saturday 26th of December."),
    ("Due 31/1", "Due 31 slash 1."),  # no day name, but it can't be 31 out of 1
    # a date in either order, or a count
    ("Mon 5/6", "Monday 5 slash 6."),
    ("Mon 12/25", "Monday 12 slash 25."),
    ("Mon 10/12 tests passed", "Monday 10 slash 12 tests passed."),
    ("Mon 31/2", "Monday 31 slash 2."),
    ("Open Mon-Sun 24/7", "Open Monday to Sunday 24 7."),
    # only a count
    ("Mon 25/30 tests passed", "Monday 25 out of 30 tests passed."),
    ("Mon 0/5 tests passed", "Monday 0 out of 5 tests passed."),
    ("Mon: 5/6 tests passed", "Monday: 5 out of 6 tests passed."),
])
def test_short_dates_after_a_day(written, said):
    assert speakable(written) == said


def test_dashes_between_numbers_are_to_and_spaced_ones_a_pause():
    assert speakable("Pages 10–20") == "Pages 10 to 20."
    assert speakable("It works – mostly") == "It works, mostly."


def test_vs_is_versus_only_in_lower_case():
    assert speakable("Tabs vs spaces in VS Code") == "Tabs versus spaces in VS Code."
    assert speakable("E.g. this") == "for example this."


def test_durations_and_decades():
    assert speakable("It took 2m 13s") == "It took 2 minutes 13 seconds."
    assert speakable("About 1h 30m left") == "About 1 hour 30 minutes left."
    assert speakable("Build: 1h30m") == "Build: 1 hour 30 minutes."
    assert speakable("Music from the 90s and the 2010s") == "Music from the 90s and the 2010s."
    assert speakable("A 30s timeout and a 10 m cable") == "A 30 seconds timeout and a 10 metres cable."
    assert speakable("Use 1x speed, 1,000 m") == "Use 1 time speed, 1,000 metres."


@pytest.mark.parametrize("written, said", [
    ("took 45m to build", "took 45 minutes to build."),
    ("It takes about 10-15m, and lasted 1m", "It takes about 10-15 minutes, and lasted 1 minute."),
    ("It took me ~45 m", "It took me about 45 minutes."),
    ("Failed 5m ago, after a 30m timeout", "Failed 5 minutes ago, after a 30 minutes timeout."),
    ("The wall is 3m high and 5m x 4m", "The wall is 3 metres high and 5 metres x 4 metres."),
    ("It flies at 5m/s", "It flies at 5 metres per second."),
    ("The shed is 40 m from the house", "The shed is 40 metres from the house."),
    # minutes, metres or millions: as written
    ("Turn left in 100m, wait for the 5m mark", "Turn left in 100m, wait for the 5m mark."),
    ("Back in 45 m, or after 10 m", "Back in 45 m, or after 10 m."),
    ("The film took 45m at the box office", "The film took 45m at the box office."),
    ("It takes 10m of rope", "It takes 10m of rope."),
])
def test_an_m_is_minutes_or_metres_only_where_the_words_say_which(written, said):
    assert speakable(written) == said


def test_c_sharp_keeps_its_sharp():
    assert speakable("C# and F#") == "C sharp and F sharp."
    assert speakable("Written in `C#`/F#, see #12") == "Written in C sharp or F sharp, see number 12."
    assert speakable("## About C#") == "About C sharp."


def test_signs_are_said_before_emoji_are_dropped():
    assert speakable("It's 21°C outside") == "It's 21 degrees Celsius outside."
    assert speakable("✓ tests pass, ✗ lint") == "done, tests pass, failed, lint."
    assert speakable("Step 1️⃣ first") == "Step 1 first."
    assert speakable("It takes about ~5 minutes") == "It takes about 5 minutes."
    assert speakable("Use it if x > 5 and y < 3, or a != b, a == b") == (
        "Use it if x more than 5 and y less than 3, or a is not b, a equals b."
    )


class RemoteEntryNotFoundError(Exception):
    """Named like huggingface_hub's 404 for a file that isn't there."""


def test_a_voice_that_does_not_exist_falls_back_once(monkeypatch, caplog):
    from wrong_number import speech

    monkeypatch.setattr(speech, "_kokoro_installed", lambda: True)
    tried = []

    def load(self):
        tried.append(self.voice_name)
        if self.voice_name in ("bf_nobody", "en_GB-nobody-medium"):
            raise RemoteEntryNotFoundError(self.voice_name)
        return "voice"

    monkeypatch.setattr(Speaker, "_load_voice", load)
    s = Speaker("bf_nobody")
    assert s._load() == "voice" and s.voice_name == "bf_alice" and tried == ["bf_nobody", "bf_alice"]
    assert "there is no voice bf_nobody" in caplog.text
    s = Speaker("en_GB-nobody-medium")
    assert s._load() == "voice" and s.voice_name == speech.FALLBACK_VOICE


def test_a_network_error_is_not_taken_for_a_missing_voice(monkeypatch):
    from wrong_number import speech

    def load(self):
        raise OSError("network down")

    monkeypatch.setattr(Speaker, "_load_voice", load)
    s = Speaker("en_GB-jenny_dioco-medium")
    try:
        s._load()
    except OSError:
        pass
    else:
        raise AssertionError("expected the network error")
    assert s.voice_name == speech.FALLBACK_VOICE


def test_non_english_kokoro_voices_use_the_default(monkeypatch, caplog):
    from wrong_number import speech

    monkeypatch.setattr(speech, "_kokoro_installed", lambda: True)
    s = Speaker("jf_alpha")
    assert s.engine == "kokoro" and s.voice_name == "bf_alice"
    assert "isn't an English Kokoro voice" in caplog.text


def test_odd_long_text_is_cleaned_quickly():
    import time

    for text in ("*a " * 30000, "~~a " * 30000, "a-@." * 30000, ("_a " * 400 + "\n") * 200, "word " * 100000,
                 "- a\n\n" + "    *\n\n" * 3000, "took 5m x " * 3000, "$1-" * 10000, "€5 m " * 6000):
        start = time.perf_counter()
        out = speakable(text)
        assert time.perf_counter() - start < 1 and len(out) < 1600


def test_signs_alone_say_nothing():
    assert speakable("👍") == "" and speakable("...") == "" and speakable("---") == ""


def test_paths_urls_and_commands_in_backticks():
    assert speakable("Use `\\` on Windows") == "Use backslash on Windows."
    assert speakable("Edit `~/Apps/wrongnumber-voice/src/wrong_number/speech.py`") == (
        "Edit home slash, wrong number slash speech.py."
    )
    assert speakable("Edit ~/.config/wrong-number/config.toml now") == (
        "Edit home slash, wrong-number slash config.toml now."
    )
    assert speakable("Open `https://example.org/a_b` now") == "Open a link now."
    assert speakable('Run `pip install -e ".[test]"` first') == "Run pip install e test first."
    assert speakable("It's in C:\\Users\\me\\AppData\\Local") == "It's in C drive slash, AppData slash Local."


def test_addresses_are_not_times():
    assert speakable("Connect to 10.0.0.1:22 at 9:30") == "Connect to 10.0.0.1:22 at 9 30."


def test_abbreviations_do_not_end_sentences():
    assert sentences(speakable("Ask Dr. Jones and Mr. Smith about U.S. policy. Then go.")) == [
        "Ask Dr Jones and Mr Smith about US policy.",
        "Then go.",
    ]
    assert sentences(speakable("Cats, dogs, etc. Then birds.")) == ["Cats, dogs, and so on.", "Then birds."]


def test_tables_without_outer_bars_and_indented_code():
    assert speakable("Model | Size\n--- | ---\nsmall.en | 466 MB") == "small.en, Size 466 megabytes."
    out = speakable("Run this:\n\n    make build\n    make test\n\nThen wait.")
    assert out == "Run this.\n\nThere's some code in the chat.\n\nThen wait."
    assert speakable("- item\n\n    more about the item") == "item.\n\nmore about the item."


def test_indented_paragraphs_of_a_list_item_are_read():
    assert speakable("- item\n\n    First.\n\n    Second.\n\n    Third.") == "item.\n\nFirst.\n\nSecond.\n\nThird."
    assert speakable("1. one\ncarried on\n\n    First.\n\n    Second.") == "1, one. carried on.\n\nFirst.\n\nSecond."
    assert speakable("- a\n    - b\n\n        Of b.\n\n    Of a.") == "a. b.\n\nOf b.\n\nOf a."
    assert speakable("-   item\n\n        More.") == "item.\n\nThere's some code in the chat."
    assert speakable("-   item\n\n       More.") == "item.\n\nMore."
    code = "There's some code in the chat."
    # indented code in a list item, and after the list
    assert speakable("- item\n\n  Run:\n\n      make\n\n      make test\n\n    Then wait.") == (
        f"item.\n\nRun.\n\n{code}\n\nThen wait."
    )
    assert speakable("- item\n\n    More.\n\nRun:\n\n    make\n\n    make test") == (
        f"item.\n\nMore.\n\nRun.\n\n{code}"
    )


def test_render_pauses_and_writes_an_ogg_voice_message(tmp_path, monkeypatch):
    np = pytest.importorskip("numpy")
    av = pytest.importorskip("av")
    from wrong_number import speech

    rate = 24000
    said = []

    def sentence_audio(self, sentence):
        said.append(sentence)
        return np.full(rate // 2, 0.5, dtype=np.float32), rate  # half a second of sound for each sentence

    monkeypatch.setattr(Speaker, "_sentence_audio", sentence_audio)
    s = Speaker("en_GB-jenny_dioco-medium")
    s._voice = object()  # loaded
    audio, got_rate = s._render("One. Two.\n\nThree.")
    assert said == ["One.", "Two.", "Three."] and got_rate == rate
    expected = 1.5 + speech.SENTENCE_PAUSE + speech.PARAGRAPH_PAUSE
    assert abs(len(audio) / rate - expected) < 0.01
    quiet = audio[rate // 2 : rate // 2 + int(speech.SENTENCE_PAUSE * rate)]
    assert not quiet.any()

    out = tmp_path / "reply.ogg"
    seconds = s._run("One. Two.\n\nThree.", out)
    assert abs(seconds - expected) < 0.01
    with av.open(str(out)) as f:
        assert f.format.name == "ogg" and f.streams.audio[0].codec_context.name == "opus"
        decoded = sum(frame.samples for frame in f.decode(audio=0)) / 48000
    assert abs(decoded - expected) < 0.1


def test_etc_before_vs_and_done_with_a_tick():
    assert speakable("Cats, etc. vs. dogs") == "Cats, and so on versus dogs."
    assert speakable("All done ✅!") == "All done!"


@pytest.mark.parametrize("written, said", [
    ("Lunch on Fri", "Lunch on Friday."),
    ("Due Thu 31 Dec", "Due Thursday 31st of December."),
    ("Open Mon-Fri 09:00-17:30", "Open Monday to Friday 9 o'clock to 17 30."),
    ("Ask on Wed. at noon", "Ask on Wednesday at noon."),
    ("See you Sun. Bring cake", "See you Sunday. Bring cake."),
    ("Sat 2 Jan, or Sun morning", "Saturday 2nd of January, or Sunday morning."),
    ("In Jan or since Sept 2026", "In January or since September 2026."),
    ("Jan sat in the Sun. Sat down again", "Jan sat in the Sun. Sat down again."),
    ("Monday the Fringe march", "Monday the Fringe march."),
    ("Sun's out, bring the Sat-nav", "Sun's out, bring the Sat-nav."),
    ("Sun Microsystems and sun.com", "Sun Microsystems and sun.com."),
    ("Sat at the desk. Sat and waited", "Sat at the desk. Sat and waited."),
    ("Sun and moon", "Sun and moon."),
    ("Sun Jan 3, Sat December 5 and Sun May 9", "Sunday January 3, Saturday December 5 and Sunday May 9."),
    ("Sat/Sun, Sat and Sun, Sat at 3pm, Sun until noon",
     "Saturday or Sunday, Saturday and Sunday, Saturday at 3pm, Sunday until noon."),
    ("(Sat) or Sun, 10 to 5", "(Saturday) or Sunday, 10 to 5."),
])
def test_short_days_and_months_are_said_in_full(written, said):
    assert speakable(written) == said


@pytest.mark.parametrize("written, said", [
    ("Paid EUR 43.20 today", "Paid 43 euros 20 today."),
    ("€1 or 1,234.05 EUR", "1 euro or 1234 euros and 5 cents."),
    ("It cost $12.00.", "It cost 12 dollars."),
    ("Only £0.50 off", "Only 50 pence off."),
])
def test_amounts_are_said_the_way_people_do(written, said):
    assert speakable(written) == said


@pytest.mark.parametrize("written, said", [
    ("It costs $10-$20 a month.", "It costs 10 to 20 dollars a month."),
    ("€10–€20 a month", "10 to 20 euros a month."),
    ("$3-5, EUR 10-20 or 10€-20€", "3 to 5 dollars, 10 to 20 euros or 10 to 20 euros."),
    ("£9.50-£12 or £0.50–£0.80", "9 pounds 50 to 12 pounds or 50 pence to 80 pence."),
    ("$3-5 million, $900k-$1.2m", "3 to 5 million dollars, 900 thousand to 1.2 million dollars."),
    # not a range from low to high, so the numbers alone, and never a minus
    ("$20-$10", "20 dollars-10 dollars."),
    ("$10-€20", "10 dollars-20 euros."),
    ("$5m-$3m", "5 million dollars-3 million dollars."),
    ("$10-$20 = -$10", "10 dollars-20 dollars equals minus 10 dollars."),
    ("Paid $5 - 3 items", "Paid $5 - 3 items."),
    ("€10-20%", "€10-20 percent."),
])
def test_price_ranges(written, said):
    assert speakable(written) == said


@pytest.mark.parametrize("written, said", [
    ("$3 million", "3 million dollars."),
    ("a €5m loan", "a 5 million euros loan."),
    ("$1.5m and $1.5 M", "1.5 million dollars and 1.5 million dollars."),
    ("£2bn, $3 Billion, $20k, 5m EUR", "2 billion pounds, 3 billion dollars, 20 thousand dollars, 5 million euros."),
    ("€5,5m of €1,234m", "5.5 million euros of 1,234 million euros."),
    ("-$5m", "minus 5 million dollars."),
    # more than one reading, or none: as written
    ("$5 k", "$5 k."),
    ("$5mm", "$5mm."),
    ("€20pp", "€20pp."),
    ("C$20", "C$20."),
    ("A 5 m cable for €5 m-long runs", "A 5 metres cable for €5 m-long runs."),
])
def test_thousands_and_millions_of_money(written, said):
    assert speakable(written) == said


@pytest.mark.parametrize("written, said", [
    ("Balance: -$20", "Balance: minus 20 dollars."),
    ("It changed by -€1.50 (-£2)", "It changed by minus 1 euro 50 (minus 2 pounds)."),
    ("US$5, $1,234.05, 3 €", "5 dollars, 1234 dollars and 5 cents, 3 euros."),
    ("2 €5 coins", "2 5 euros coins."),
    ("Bus 14 EUR 20", "Bus 14 EUR 20."),  # 14 euros or 20
    ("A 2 GB, 5 MB and €5 MB", "A 2 gigabytes, 5 megabytes and 5 euros MB."),
])
def test_minus_and_the_currency_of_a_number(written, said):
    assert speakable(written) == said


def test_there_is_a_pause_at_a_semicolon_and_a_colon():
    assert clauses("The plumber is Friday; the dentist: Monday.") == ["The plumber is Friday,", "the dentist,", "Monday."]
    assert clauses("At 3:1; done.") == ["At 3:1,", "done."] and clauses("One thing.") == ["One thing."]
    assert speakable("Dentist 09:30 · Call the bank") == "Dentist 9 30; Call the bank."
    np = pytest.importorskip("numpy")

    class Voice(Speaker):
        def _clause_audio(self, clause):
            return np.ones(100, dtype=np.float32), 1000

    audio, rate = Voice()._sentence_audio("One; two; three.")
    assert len(audio) == 300 + 2 * int(CLAUSE_PAUSE * rate)
