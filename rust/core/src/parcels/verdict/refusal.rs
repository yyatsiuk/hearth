//! `engine.detect.refusal`
use crate::data::detect_check_page::HOLDING_UNITS;
use crate::data::detect_refusal::ALMOST_EMPTY;
use crate::patterns::detect_refusal as pat;
use crate::py::{fold, lines, strip, units};

pub fn only_refuses<'a>(title: &'a str, names: &[&'a str], text: &'a str) -> Option<&'a str> {
    if units(text) as i64 >= ALMOST_EMPTY {
        return None;
    }
    let lines: Vec<&str> = lines(text)
        .into_iter()
        .map(|line| strip(strip(line).trim_start_matches('#')))
        .filter(|bare| !bare.is_empty())
        .collect();
    let first = *lines.first()?;
    let named = std::iter::once(title)
        .chain(names.iter().copied())
        .chain(std::iter::once(first))
        .map(strip)
        .find(|n| pat::DENIED.whole(n).is_some())?;
    let titles: Vec<String> = std::iter::once(title).chain(names.iter().copied()).map(|n| fold(strip(n))).collect();
    lines
        .iter()
        .filter(|line| !titles.contains(&fold(line)))
        .flat_map(|line| pat::SENTENCE_END.split(line).into_iter().flatten())
        .all(of_a_refusal)
        .then_some(named)
}

fn of_a_refusal(sentence: &str) -> bool {
    if pat::DENIED.whole(sentence).is_some() || pat::BESIDE.whole(sentence).is_some() {
        return true;
    }
    pat::VISITOR.is(sentence) && pat::REFUSED.is(sentence) && !pat::ABOUT_REFUSALS.is(sentence)
}

pub fn only_asks_proof<'a>(title: &'a str, names: &[&'a str], text: &'a str) -> Option<&'a str> {
    if units(text) as i64 >= HOLDING_UNITS {
        return None;
    }
    let lines: Vec<&str> = lines(text)
        .into_iter()
        .map(|line| strip(strip(line).trim_start_matches('#')))
        .filter(|bare| !bare.is_empty())
        .collect();
    let first = *lines.first()?;
    let named = std::iter::once(title)
        .chain(names.iter().copied())
        .chain(std::iter::once(first))
        .map(strip)
        .find(|n| pat::PROOF.whole(n).is_some())?;
    let titles: Vec<String> = std::iter::once(title).chain(names.iter().copied()).map(|n| fold(strip(n))).collect();
    lines
        .iter()
        .filter(|line| !titles.contains(&fold(line)))
        .flat_map(|line| pat::SENTENCE_END.split(line).into_iter().flatten())
        .all(of_a_check)
        .then_some(named)
}

fn of_a_check(sentence: &str) -> bool {
    if pat::PROOF.whole(sentence).is_some() || pat::ASIDE.whole(sentence).is_some() || pat::BESIDE.whole(sentence).is_some() {
        return true;
    }
    pat::ADDRESSED.is(sentence) && pat::CHECKING.is(sentence) && !pat::ABOUT_CHECKS.is(sentence)
}
