// pattic-card.typ — one PATTIC record as an A4 card (template version 1), compiled by typst-service's POST /pattic-card.
//
// Kept here, beside pattic/pdf.py, which writes its data. typst-service lays it out from a copy, with its own Typst
// and fonts: a change here reaches readers once the copy is deployed. A change to the data's shape is a new version.
//
// pattic/pdf.py sends data, never markup. The service writes it as data.json beside this file, and every string is
// printed as text, so nothing in a record can become Typst syntax. All wording comes with the data.
//   site, made, title, summary                text
//   lang                                      the language of the card, eg: "hi"; without it "en"
//   kind                                      { name, colour }: the label and its "#rrggbb"
//   area                                      the law area, or ""
//   boxes                                     [{ label, value, note }]: the row of cards
//   sections                                  [{ heading, and one of
//                                                markdown: text
//                                                table:    { columns: [text], rows: [[text]] }
//                                                details:  [[label, text]]
//                                                lines:    [text] }]
//   foot                                      [{ text, url }]: url is written out in full and is a link; "" for none
#let data = json("data.json")

#let ink = rgb("#211e1c")
#let quiet = rgb("#6e635e")
#let rule = rgb("#d2cabc")
#let blue = rgb("#003bb2")
#let hairline = line(length: 100%, stroke: 0.75pt + rule)
#let small(body, fill: quiet, size: 9pt) = text(size: size, fill: fill, body)
#let web(url) = link(url, text(fill: blue, url))
// Each character is drawn by the first of these that has it: Geist for Latin, then one face for each Indian script.
// Devanagari comes first of them, because the danda (।) that most of the scripts share is Devanagari's.
#let fonts = ("Geist", "Noto Sans Devanagari", "Noto Sans Bengali", "Noto Sans Gujarati", "Noto Sans Gurmukhi",
  "Noto Sans Kannada", "Noto Sans Malayalam", "Noto Sans Meetei Mayek", "Noto Sans Oriya", "Noto Sans Tamil",
  "Noto Sans Telugu", "Noto Sans Arabic")

#set document(title: data.title, author: data.site)
#set page(paper: "a4", margin: 42pt, footer-descent: 12pt, footer: context {
  let pages = counter(page).final().first()
  if pages > 1 { align(right, small[#counter(page).get().first() / #pages]) }
})
#set text(font: fonts, size: 10.5pt, fill: ink, lang: data.at("lang", default: "en"), region: "IN")
#set par(leading: 0.7em, spacing: 1em, justify: false)
#set block(spacing: 15pt)
// A run of letters and digits with nowhere to break (a file's id in an address) may break after every 8th: a space of no
// width is printed there. Only the printed text has it, not a link's target.
#show regex("[0-9A-Za-z%_]{25,}"): run => run.text.replace(regex(".{8}"), part => part.text + sym.zws)
#show heading: set text(weight: 600)
#show heading.where(level: 1): set text(size: 21pt)
#show heading.where(level: 1): set par(leading: 0.45em)
#show heading.where(level: 1): set block(below: 13pt)
#show heading.where(level: 2): set text(size: 13pt)
#show heading.where(level: 2): set block(above: 19pt, below: 10pt, sticky: true)
#show heading.where(level: 3): set text(size: 11pt)

#grid(columns: (1fr, auto), align: (left + bottom, right + bottom),
  text(size: 16pt, weight: 600, tracking: 0.04em, data.site), small(data.made))
#hairline

#{
  let colour = rgb(data.kind.colour)
  let pill = box(inset: (x: 6pt, y: 3.5pt), radius: 99pt, stroke: 0.75pt + colour,
    text(size: 9.5pt, weight: 500, fill: colour, data.kind.name))
  grid(columns: 2, column-gutter: 7pt, align: horizon, pill, text(fill: quiet, data.area))
}

#heading(level: 1, data.title)
#if data.summary != "" { par(text(size: 11.5pt, data.summary)) }

#if data.boxes.len() > 0 {
  grid(columns: (1fr,) * data.boxes.len(), column-gutter: 9pt, rows: auto,
    ..data.boxes.map(card => grid.cell(inset: 11pt, stroke: 0.75pt + rule, {
      set par(leading: 0.5em, spacing: 6pt)
      par(small(card.label))
      par(text(weight: 600, card.value))
      if card.note != "" { par(small(fill: ink, card.note)) }
    })))
}

// Only for a record with a longer text: the package is not needed for any other card.
#let markdown(source) = {
  import "@preview/cmarker:0.1.10"
  cmarker.render(source, raw-typst: false, h1-level: 3, scope: (
    // Nothing is sent beside the text, and only web and email addresses become links, as on the site.
    image: (source, alt: none, ..args) => if alt != none { alt },
    link: (target, body) => if type(target) == str and target.starts-with(regex("(?i)(https?://|mailto:)")) { link(target, text(fill: blue, body)) } else { body },
  ))
}

#for section in data.sections {
  heading(level: 2, section.heading)
  if "markdown" in section { markdown(section.markdown) }
  if "table" in section {
    let cells = section.table
    table(columns: (auto,) + (1fr,) * (cells.columns.len() - 1), stroke: (x: none, y: 0.75pt + rule), align: left,
      inset: (x, y) => (left: 0pt, right: if x + 1 < cells.columns.len() { 24pt } else { 0pt }, y: 6pt),
      table.header(..cells.columns.map(name => small(name))),
      ..cells.rows.flatten())
  }
  if "details" in section {
    grid(columns: (120pt, 1fr), inset: (y: 5.5pt), align: horizon, stroke: (bottom: 0.75pt + rule),
      ..section.details.map(((label, value)) => (small(label), value)).flatten())
  }
  if "lines" in section { for entry in section.lines { par(spacing: 7pt, entry) } }
}

// At the foot of the last page, kept together.
#v(1fr)
#block(breakable: false, width: 100%, above: 15pt, {
  hairline
  set par(leading: 0.55em, spacing: 5pt)
  for row in data.foot { par(small(size: 8.5pt, { row.text; if row.url != "" { web(row.url) } })) }
})
