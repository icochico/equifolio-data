"""Form 4 names its reporting owner surname first; a profile reads it forward."""
from __future__ import annotations

from src.transform.person_name import forward_name


def test_surname_first_is_turned_around():
    # Energous' 10-K is signed "Mallorie Burak"; her Form 4s say "Burak Mallorie Sara".
    assert forward_name("Burak Mallorie Sara") == "Mallorie Sara Burak"
    assert forward_name("Ternus John") == "John Ternus"
    assert forward_name("Patel Rahul G.") == "Rahul G. Patel"


def test_all_capitals_are_set_in_title_case():
    assert forward_name("ROBERSON DAVID EARLE") == "David Earle Roberson"
    assert forward_name("DODSON J MICHAEL") == "J Michael Dodson"
    assert forward_name("O'BRIEN MARY-KATE") == "Mary-Kate O'Brien"


def test_mixed_case_is_kept_as_filed():
    # Title-casing would turn McDonald into Mcdonald.
    assert forward_name("McDonald Ian") == "Ian McDonald"


def test_a_suffix_stays_at_the_end():
    assert forward_name("Smith John A Jr.") == "John A Smith Jr."
    assert forward_name("JONES ROBERT III") == "Robert Jones III"


def test_a_comma_marks_the_surname():
    assert forward_name("Van Der Berg, Anna") == "Anna Van Der Berg"


def test_a_single_word_or_blank_is_returned_unchanged():
    assert forward_name("Madonna") == "Madonna"
    assert forward_name("") == ""
    assert forward_name("  ") == ""


def test_a_middle_initial_v_is_not_a_suffix():
    assert forward_name("Smith John V") == "John V Smith"


def test_a_comma_before_the_suffix_is_dropped():
    assert forward_name("Smith, John, Jr.") == "John Smith Jr."
