// Custom offline Cover Letter template matching cv.typ (Clean Nordic sans-serif).
#let data = json(bytes(sys.inputs.data))
#let raw_body_size = float(sys.inputs.at("body_font_size_pt", default: "10.0"))
#assert(
  raw_body_size >= 9.0 and raw_body_size <= 12.0,
  message: "body_font_size_pt must be strictly within [9.0, 12.0]",
)
#let body_size = raw_body_size * 1pt

#let accent = rgb("#26428b")
#let heading_ink = rgb("#0f172a")
#let ink = rgb("#1e293b")
#let muted = rgb("#475569")
#let dot_color = rgb("#94a3b8")
#let rule_color = rgb("#cbd5e1")

#set page(
  paper: "a4",
  margin: (top: 2.35cm, bottom: 2.2cm, left: 2.55cm, right: 2.55cm),
)
#set text(
  font: ("Inter", "Liberation Sans", "DejaVu Sans"),
  size: body_size,
  fill: ink,
  lang: data.language,
  number-type: "lining",
)
#set par(leading: 1.04em, spacing: 1.5em, justify: false)

#let has-text(val) = val != none and val.trim() != ""

#let display-url(url) = {
  let clean = url.trim()
  if clean.starts-with("https://") {
    clean = clean.slice(8)
  } else if clean.starts-with("http://") {
    clean = clean.slice(7)
  }
  if clean.starts-with("www.") {
    clean = clean.slice(4)
  }
  if clean.ends-with("/") and clean.len() > 1 {
    clean = clean.slice(0, clean.len() - 1)
  }
  clean
}

#let format-link(url) = {
  let href = if url.starts-with("http://") or url.starts-with("https://") {
    url
  } else {
    "https://" + url
  }
  link(href)[#display-url(url)]
}

#let sep = [#h(0.6em)#text(fill: dot_color)[·]#h(0.6em)]

#let render-header(d) = {
  let direct = ()
  direct.push(link("mailto:" + d.email)[#d.email])
  if has-text(d.at("phone", default: none)) {
    direct.push([#d.phone])
  }
  if has-text(d.at("location", default: none)) {
    direct.push([#d.location])
  }

  let profiles = ()
  if has-text(d.at("linkedin_url", default: none)) {
    profiles.push(format-link(d.linkedin_url))
  }
  if has-text(d.at("github_url", default: none)) {
    profiles.push(format-link(d.github_url))
  }
  if has-text(d.at("website_url", default: none)) {
    profiles.push(format-link(d.website_url))
  }

  let header_rows = (
    text(size: 21pt, weight: "bold", fill: heading_ink, tracking: -0.02em)[#d.full_name],
    1.1em,
    text(size: 9.0pt, fill: muted)[#direct.join(sep)],
  )
  if profiles.len() > 0 {
    header_rows.push(0.65em)
    header_rows.push(text(size: 9.0pt, fill: accent)[#profiles.join(sep)])
  }
  header_rows.push(1.3em)
  header_rows.push(line(length: 100%, stroke: 1.1pt + accent))

  block(breakable: false, above: 0pt, below: 0pt)[
    #stack(dir: ttb, spacing: 0pt, ..header_rows)
  ]
}

#render-header(data)

#block(breakable: false, above: 2.55em, below: 2.45em)[
  #grid(
    columns: (1fr, auto),
    gutter: 1.0em,
    align: (left, top + right),
    stack(
      dir: ttb,
      spacing: 0.65em,
      text(size: body_size + 1.2pt, weight: "semibold", fill: heading_ink)[#data.recipient_company],
      text(size: body_size, weight: "medium", fill: accent)[#data.role_title],
    ),
    [#text(size: body_size - 0.5pt, fill: muted, number-width: "tabular")[#data.date_str]],
  )
]

#block(breakable: false, above: 0pt, below: 1.55em)[
  #text(weight: "medium", fill: heading_ink)[#data.greeting]
]

#for (idx, paragraph) in data.paragraphs.enumerate() {
  block(
    above: 0pt,
    below: if idx < data.paragraphs.len() - 1 { 1.5em } else { 0pt },
  )[#paragraph]
}

#block(breakable: false, above: 2.55em, below: 0pt)[
  #stack(
    dir: ttb,
    spacing: 1.15em,
    [#data.sign_off],
    text(weight: "semibold", fill: heading_ink)[#data.full_name],
  )
]
