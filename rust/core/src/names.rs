//! Tag names as numbers: `t::DIV`. A name that is not in the list gets a number when a page brings it (`Tree::tag_of`).
macro_rules! tags { ($($n:ident $s:literal)*) => {
    #[allow(non_camel_case_types, clippy::upper_case_acronyms, dead_code)] #[repr(u16)] enum N { $($n),* }
    pub mod t { $(pub const $n: u16 = super::N::$n as u16;)* }
    pub const NAMES: &[&str] = &[$($s),*];
} }
tags! { TEXT "#text" A "a" ABBR "abbr" ADDRESS "address" ANNOTATION "annotation" AREA "area" ARTICLE "article" ASIDE "aside" AUDIO "audio"
  B "b" BASE "base" BDI "bdi" BDO "bdo" BIG "big" BLOCKQUOTE "blockquote" BODY "body" BR "br" BUTTON "button" CANVAS "canvas" CAPTION "caption"
  CENTER "center" CIRCLE "circle" CITE "cite" CODE "code" COL "col" COLGROUP "colgroup" DATA "data" DATALIST "datalist" DD "dd" DEFS "defs"
  DEL "del" DESC "desc" DETAILS "details" DFN "dfn" DIALOG "dialog" DIV "div" DL "dl" DT "dt" EM "em" EMBED "embed" FIELDSET "fieldset"
  FIGCAPTION "figcaption" FIGURE "figure" FONT "font" FOOTER "footer" FORM "form" FRAME "frame" G "g" H1 "h1" H2 "h2" H3 "h3" H4 "h4"
  H5 "h5" H6 "h6" HEAD "head" HEADER "header" HGROUP "hgroup" HR "hr" HTML "html" I "i" IFRAME "iframe" IMAGE "image" IMG "img" INPUT "input"
  INS "ins" KBD "kbd" LABEL "label" LEGEND "legend" LI "li" LINE "line" LINK "link" MAIN "main" MAP "map" MARK "mark" MATH "math"
  MENCLOSE "menclose" MENU "menu" META "meta" METADATA "metadata" METER "meter" MFENCED "mfenced" MFRAC "mfrac" MI "mi" MN "mn" MO "mo"
  MOVER "mover" MPADDED "mpadded" MPHANTOM "mphantom" MROOT "mroot" MROW "mrow" MS "ms" MSPACE "mspace" MSQRT "msqrt" MSTYLE "mstyle"
  MSUB "msub" MSUBSUP "msubsup" MSUP "msup" MTABLE "mtable" MTD "mtd" MTEXT "mtext" MTR "mtr" MUNDER "munder" MUNDEROVER "munderover"
  NAV "nav" NOSCRIPT "noscript" OBJECT "object" OL "ol" OPTGROUP "optgroup" OPTION "option" OUTPUT "output" P "p" PARAM "param" PATH "path"
  PICTURE "picture" PRE "pre" PROGRESS "progress" Q "q" RECT "rect" RP "rp" RT "rt" RUBY "ruby" S "s" SAMP "samp" SCRIPT "script"
  SEARCH "search" SECTION "section" SELECT "select" SEMANTICS "semantics" SLOT "slot" SMALL "small" SOURCE "source" SPAN "span"
  STRIKE "strike" STRONG "strong" STYLE "style" SUB "sub" SUMMARY "summary" SUP "sup" SVG "svg" SYMBOL "symbol" TABLE "table" TBODY "tbody"
  TD "td" TEMPLATE "template" TEXTAREA "textarea" TEXT_TAG "text" TFOOT "tfoot" TH "th" THEAD "thead" TIME "time" TITLE "title" TR "tr"
  TRACK "track" TSPAN "tspan" TT "tt" U "u" UL "ul" USE "use" VAR "var" VIDEO "video" WBR "wbr" COMMENT "#comment" DOCUMENT "#document" }

/// `h1` to `h6`.
pub fn heading(tag: u16) -> bool {
    (t::H1..=t::H6).contains(&tag)
}
