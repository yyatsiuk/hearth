//! What several parcels use, one module for each Python module, under the names the bench uses: `joint::drawn_tables::is_row`
//! is `engine.extract.drawn_tables.is_row`. Nobody edits these while parcels are being ported; ask for what is missing.
mod addresses;
mod dom;
pub mod json;
mod markup;
mod products;
mod words;

pub use addresses::{archive_wayback, config_connected_browser_catalog, markdown_headings, text_links, text_urls};
pub use dom::{content, page_share, snapshot_collapsed_tables, snapshot_dom, text_leaf};
pub use markup::{
    article_body, code_diff, code_fields, collapsed_panels, detect_subscription, detect_verdict, drawn_tables, markdown_math, page_completeness,
    selection_controls, snapshot_selection_values, story_lists,
};
pub use products::{product_data, product_price, product_reading, product_text_price};
pub use words::{
    output_sections, place_own_words, structured_data, text_dates, text_markdown_cells, text_ordinals, text_page_date_context, text_period_text,
    time_text, widgets,
};
pub(crate) mod call;
