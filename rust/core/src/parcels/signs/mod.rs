//! Parcel `signs`: signs of forms, checks, subscriptions, empty pages.
//!
//! One module for each Python module, its functions in Python's order and under Python's names. A comment says only what
//! the Rust does differently; the reasons for a rule stay in the Python source.
use crate::fail::R;
use crate::page::Page;
use crate::tree::Tree;
use crate::value::V;

mod documents;
mod gates;
mod output;
mod verification;

pub use documents::{document_empty_app, document_empty_article, document_link, wait_notice};
pub use gates::{detect_consent_dialog, detect_form_checks, detect_subscription};
pub use output::{output_abstract_preview, output_sections, output_withheld_content};
pub use verification::detect_verification_widget;

pub use detect_subscription::{subscription_preview, surface};
pub use detect_verification_widget::{screen_lines, timed_check, verification_notice};

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let page = || Page::from(a.get("snapshot"));
    let text = |k: &str| a.get(k).str();
    Some(match name {
        "detect_consent_dialog.has_page_body" => Ok(detect_consent_dialog::has_page_body(t, a.get("node").node(), a.get("in_main").bool()).into()),
        "detect_consent_dialog.without_consent" => Ok(detect_consent_dialog::without_consent(t, &page(), &a.get("nodes").nodes()).into()),
        "detect_form_checks.has_email_code_form" => detect_form_checks::has_email_code_form(t, &page()).map(V::from),
        "detect_form_checks.visitor_check_prompt" => detect_form_checks::visitor_check_prompt(t, &page(), text("visible")).map(V::from),
        "detect_subscription.subscription_preview" => subscription_preview(t, &page(), a.get("read").int() as usize).map(V::from),
        "detect_subscription.surface" => surface(t, a.get("root").node()).map(V::from),
        "detect_verification_widget.screen_lines" => {
            let skip = match a.get("skip") {
                V::None => None,
                held => Some(held.node()),
            };
            Ok(screen_lines(t, a.get("root").node(), skip).into())
        }
        "detect_verification_widget.timed_check" => timed_check(t, &page(), text("visible")).map(V::from),
        "detect_verification_widget.verification_notice" => verification_notice(t, &page(), text("visible")).map(V::from),
        "document_empty_app.empty_app" => document_empty_app::empty_app(t, &page(), text("markdown"), a.get("words").int()).map(V::from),
        "document_empty_article.unrendered_article" => {
            let units = a.get("retained_units").int();
            Ok(document_empty_article::unrendered_article(t, &page(), a.get("retained").node(), units).into())
        }
        "document_link.document_link" => Ok(document_link::document_link(text("markdown"), text("page_url"), a.get("words").int()).into()),
        "wait_notice.asks_to_wait" => Ok(wait_notice::asks_to_wait(text("markdown")).into()),
        "output_abstract_preview.abstract_warnings" => Ok(output_abstract_preview::abstract_warnings(text("markdown")).into()),
        "output_sections.sections" => Ok(output_sections::sections(text("markdown")).into()),
        "output_sections.strip_links" => Ok(output_sections::strip_links(text("text"), a.get("keep_labels").bool()).into()),
        "output_withheld_content.access_warnings" => Ok(output_withheld_content::access_warnings(text("markdown")).into()),
        _ => return None,
    })
}
