from __future__ import annotations

import itertools

import pytest

from hydro_fetch.equivalence import failure_report as fr


def _output_outcome(new, ruling, correction):
    if new == fr.MISSING:
        return "NEW-WRONG"
    if ruling == fr.KEPT:
        return None if new == fr.AGREES else "OLD-WRONG-PRESERVED"
    if ruling == fr.CORRECTED:
        if correction != fr.RIGHT:
            return "NEW-WRONG"
        return "OLD-WRONG" if new == fr.DIFFERS else None
    return None if new == fr.AGREES else "NEW-WRONG"


def _expected(subject, singular, stored, lift, outputs):
    if not subject:
        return "VOID"
    if not singular:
        return "REFERENCE-CHOICE"
    if stored == fr.DIFFERS:
        return "ORACLE-UNSTABLE"
    if lift == fr.DIFFERS:
        return "LIFT-WRONG"
    outcomes = [_output_outcome(*output) for output in outputs]
    for name in ("NEW-WRONG", "OLD-WRONG-PRESERVED"):
        if name in outcomes:
            return name
    if "OLD-WRONG" in outcomes:
        return "OLD-WRONG"
    return None


def _outputs(new, ruling, correction):
    return ((new, ruling, correction),)


def test_table_holds_for_every_combination():
    for subject, singular, stored, lift in itertools.product(
        fr.ANSWERS["subject_resolved"], fr.ANSWERS["reference_singular"], fr.ANSWERS["stored"], fr.ANSWERS["lift"]
    ):
        for new, ruling, correction in itertools.product(
            fr.ANSWERS["new"], fr.ANSWERS["ruling"], fr.ANSWERS["correction"]
        ):
            outputs = _outputs(new, ruling, correction)
            answers = fr.Answers(
                subject,
                singular,
                stored,
                lift,
                tuple(fr.OutputAnswers("y", *output) for output in outputs),
            )
            outcome = fr.classify(answers)
            assert (outcome and outcome.name) == _expected(subject, singular, stored, lift, outputs)


def _outcome_name(answers):
    outcome = fr.classify(answers)
    assert outcome is not None
    return outcome.name


def test_several_outputs_give_the_first_outcome_in_order():
    kept = fr.OutputAnswers("a", fr.DIFFERS, fr.KEPT)
    wrong = fr.OutputAnswers("b", fr.DIFFERS, None)
    corrected = fr.OutputAnswers("c", fr.DIFFERS, fr.CORRECTED, fr.RIGHT)
    assert _outcome_name(fr.Answers(outputs=(kept, wrong))) == "NEW-WRONG"
    assert _outcome_name(fr.Answers(outputs=(kept, corrected))) == "OLD-WRONG-PRESERVED"
    assert _outcome_name(fr.Answers(stored=fr.DIFFERS, outputs=(wrong,))) == "ORACLE-UNSTABLE"
    assert _outcome_name(fr.Answers(lift=fr.DIFFERS, outputs=(wrong,))) == "LIFT-WRONG"
    assert _outcome_name(fr.Answers(outputs=(corrected, kept))) == "OLD-WRONG-PRESERVED"


def test_accepted_corrections_are_listed_and_only_pass_without_a_failure():
    first = fr.OutputAnswers("a", fr.DIFFERS, fr.CORRECTED, fr.RIGHT)
    second = fr.OutputAnswers("b", fr.DIFFERS, fr.CORRECTED, fr.RIGHT)
    answers = fr.Answers(outputs=(first, second))
    assert _outcome_name(answers) == "OLD-WRONG"
    assert fr.accepted(answers) == ("a", "b")
    assert fr.accepted(fr.Answers(outputs=(first, fr.OutputAnswers("b", fr.DIFFERS)))) == ("a",)


def test_the_closed_set_has_no_environment_drift_and_old_wrong_is_not_an_error():
    assert fr.OUTCOME_ORDER == ("VOID", "ORACLE-UNSTABLE", "LIFT-WRONG", "NEW-WRONG", "OLD-WRONG-PRESERVED")
    assert "ENVIRONMENT-DRIFT" not in fr.ERRORS
    assert "OLD-WRONG" not in fr.ERRORS
    assert not hasattr(fr, "EnvironmentDriftError")
    assert set(fr.ERRORS) == {
        "VOID",
        "REFERENCE-CHOICE",
        "ORACLE-UNSTABLE",
        "LIFT-WRONG",
        "NEW-WRONG",
        "OLD-WRONG-PRESERVED",
    }


def test_not_registered_is_a_new_wrong_error():
    assert issubclass(fr.NotRegisteredError, fr.NewWrongError)
    assert fr.ERRORS["NEW-WRONG"] is fr.NewWrongError


def test_party_only_on_blame_and_error_types_differ():
    for name in ("VOID", "REFERENCE-CHOICE", "ORACLE-UNSTABLE", "LIFT-WRONG", "NEW-WRONG", "OLD-WRONG-PRESERVED"):
        assert not hasattr(fr.Outcome(name), "party")
    assert isinstance(fr.classify(fr.Answers(outputs=(fr.OutputAnswers("y", fr.DIFFERS),))), fr.Blame)
    assert not hasattr(fr.void("x"), "party")
    assert len(set(fr.ERRORS.values())) == len(fr.ERRORS)


def test_the_stored_value_protocol_has_no_independent_field():
    assert "independent" not in getattr(fr.StoredValue, "__annotations__", {})


def test_accepted_corrections_are_counted_and_can_be_cleared():
    fr.clear_accepted_corrections()
    assert fr.accepted_corrections() == ()
    first = fr.record_correction("_old_code_to_refactor/a.py:1-1", "y", "default")
    second = fr.record_correction("_old_code_to_refactor/a.py:1-1", "z", "other")
    assert fr.accepted_corrections() == (first, second)
    fr.clear_accepted_corrections()
    assert fr.accepted_corrections() == ()


@pytest.mark.parametrize("bad", [("unknown",)])
def test_output_answers_refuse_an_unknown_value(bad):
    with pytest.raises(ValueError):
        fr.OutputAnswers("y", bad[0])
