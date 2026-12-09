// Offline single-column ATS-friendly CV template (Clean Nordic sans-serif).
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
#let subtle = rgb("#64748b")
#let dot_color = rgb("#94a3b8")
#let rule_color = rgb("#cbd5e1")

#let labels_by_lang = (
  en: (
    profile: "Profile",
    experience: "Experience",
    projects: "Projects",
    education: "Education",
    skills: "Skills",
    certifications: "Certifications",
    languages: "Languages",
    present: "Present",
    months: (
      "01": "Jan", "02": "Feb", "03": "Mar", "04": "Apr",
      "05": "May", "06": "Jun", "07": "Jul", "08": "Aug",
      "09": "Sep", "10": "Oct", "11": "Nov", "12": "Dec",
    ),
  ),
  da: (
    profile: "Profil",
    experience: "Erfaring",
    projects: "Projekter",
    education: "Uddannelse",
    skills: "Kompetencer",
    certifications: "Certificeringer",
    languages: "Sprog",
    present: "Nu",
    months: (
      "01": "Jan", "02": "Feb", "03": "Mar", "04": "Apr",
      "05": "Maj", "06": "Jun", "07": "Jul", "08": "Aug",
      "09": "Sep", "10": "Okt", "11": "Nov", "12": "Dec",
    ),
  ),
)
#let labels = labels_by_lang.at(data.language, default: labels_by_lang.en)

#set page(
  paper: "a4",
  margin: (top: 1.55cm, bottom: 1.5cm, left: 1.75cm, right: 1.75cm),
)
#set text(
  font: ("Inter", "Liberation Sans", "DejaVu Sans"),
  size: body_size,
  fill: ink,
  lang: data.language,
  number-type: "lining",
)
#set par(leading: 0.65em, spacing: 0.55em, justify: false)
#set list(
  marker: text(fill: accent, size: 0.85em)[•],
  indent: 0.15em,
  body-indent: 0.58em,
  spacing: 0.48em,
)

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

#let format-date(raw) = {
  let s = raw.trim()
  let parts = s.split("-")
  if parts.len() == 2 and parts.at(0).len() == 4 and parts.at(1).len() == 2 {
    let month_name = labels.months.at(parts.at(1), default: none)
    if month_name != none {
      return month_name + " " + parts.at(0)
    }
  }
  s
}

#let sep = text(fill: dot_color)[  ·  ]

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
    text(size: 19pt, weight: "bold", fill: heading_ink, tracking: -0.02em)[#d.full_name],
    v(0.45em),
    text(size: 8.6pt, fill: muted)[#direct.join(sep)],
  )
  if profiles.len() > 0 {
    header_rows.push(v(0.3em))
    header_rows.push(text(size: 8.6pt, fill: accent)[#profiles.join(sep)])
  }
  header_rows.push(v(0.72em))
  header_rows.push(line(length: 100%, stroke: 1.1pt + accent))

  block(breakable: false, above: 0pt, below: 0pt)[
    #stack(dir: ttb, spacing: 0pt, ..header_rows)
  ]
}

#let section-heading(title, top_space: 1.2em) = {
  block(breakable: false, above: top_space, below: 0.58em)[
    #stack(
      dir: ttb,
      spacing: 0.32em,
      text(size: body_size + 0.5pt, weight: "bold", fill: accent, tracking: 0.03em)[#title],
      line(length: 100%, stroke: 0.55pt + rule_color),
    )
  ]
}

#let render-bullet(b) = {
  if has-text(b.at("lead", default: none)) {
    list.item([#text(weight: "semibold", fill: heading_ink)[#(b.lead + ":")] #b.text])
  } else {
    list.item([#b.text])
  }
}

#let render-highlight(h) = {
  let parts = h.split(": ")
  if parts.len() >= 2 and parts.at(0).len() <= 28 {
    let lead = parts.at(0)
    let rest = parts.slice(1).join(": ")
    list.item([#text(weight: "semibold", fill: heading_ink)[#(lead + ":")] #rest])
  } else {
    list.item([#h])
  }
}

#let render-experience(experiences) = {
  if experiences.len() == 0 { return }
  section-heading(labels.experience)
  for (idx, exp) in experiences.enumerate() {
    let start_str = format-date(exp.start_date)
    let end_str = if has-text(exp.at("end_date", default: none)) {
      format-date(exp.end_date)
    } else {
      labels.present
    }
    let date_range = start_str + " – " + end_str

    block(
      breakable: false,
      above: if idx == 0 { 0pt } else { 0.9em },
      below: if exp.bullets.len() > 0 { 0.5em } else { 0pt },
    )[
      #stack(
        dir: ttb,
        spacing: 0.28em,
        grid(
          columns: (1fr, auto),
          gutter: 0.8em,
          align: (left, right),
          [#text(weight: "semibold", fill: heading_ink)[#exp.title]],
          [#text(size: body_size - 0.8pt, fill: muted, number-width: "tabular")[#date_range]],
        ),
        grid(
          columns: (1fr, auto),
          gutter: 0.8em,
          align: (left, right),
          [#text(size: body_size - 0.4pt, weight: "medium", fill: muted)[#exp.company]],
          if has-text(exp.at("location", default: none)) {
            [#text(size: body_size - 0.8pt, fill: subtle)[#exp.location]]
          } else {
            []
          },
        ),
      )
    ]
    if exp.bullets.len() > 0 {
      for b in exp.bullets {
        render-bullet(b)
      }
    }
  }
}

#let render-projects(projects) = {
  if projects.len() == 0 { return }
  section-heading(labels.projects)
  for (idx, proj) in projects.enumerate() {
    block(
      breakable: false,
      above: if idx == 0 { 0pt } else { 0.8em },
      below: if proj.bullets.len() > 0 { 0.46em } else { 0pt },
    )[
      #grid(
        columns: (1fr, auto),
        gutter: 0.8em,
        align: (left, right),
        [#text(weight: "semibold", fill: heading_ink)[#proj.name]],
        if has-text(proj.at("url", default: none)) {
          [#text(size: body_size - 1.0pt, fill: accent)[#format-link(proj.url)]]
        } else {
          []
        },
      )
    ]
    if proj.bullets.len() > 0 {
      for b in proj.bullets {
        render-bullet(b)
      }
    }
  }
}

#let render-education(education) = {
  if education.len() == 0 { return }
  section-heading(labels.education)
  for (idx, edu) in education.enumerate() {
    let has_start = has-text(edu.at("start_date", default: none))
    let has_end = has-text(edu.at("end_date", default: none))
    let date_range = if has_start and has_end {
      format-date(edu.start_date) + " – " + format-date(edu.end_date)
    } else if has_end {
      format-date(edu.end_date)
    } else if has_start {
      format-date(edu.start_date) + " – " + labels.present
    } else {
      ""
    }

    block(
      breakable: false,
      above: if idx == 0 { 0pt } else { 0.8em },
      below: if edu.highlights.len() > 0 { 0.5em } else { 0pt },
    )[
      #stack(
        dir: ttb,
        spacing: 0.28em,
        grid(
          columns: (1fr, auto),
          gutter: 0.8em,
          align: (left, right),
          [#text(weight: "semibold", fill: heading_ink)[#edu.degree]],
          if date_range != "" {
            [#text(size: body_size - 0.8pt, fill: muted, number-width: "tabular")[#date_range]]
          } else {
            []
          },
        ),
        grid(
          columns: (1fr, auto),
          gutter: 0.8em,
          align: (left, right),
          [#text(size: body_size - 0.4pt, weight: "medium", fill: muted)[#edu.institution]],
          if has-text(edu.at("location", default: none)) {
            [#text(size: body_size - 0.8pt, fill: subtle)[#edu.location]]
          } else {
            []
          },
        ),
      )
    ]
    if edu.highlights.len() > 0 {
      for h in edu.highlights {
        render-highlight(h)
      }
    }
  }
}

#let render-skills(skills) = {
  let non_empty = skills.filter(s => s.items.len() > 0)
  if non_empty.len() == 0 { return }
  section-heading(labels.skills)
  grid(
    columns: (auto, 1fr),
    column-gutter: 1.05em,
    row-gutter: 0.5em,
    ..non_empty.map(cat => (
      [#text(weight: "semibold", fill: heading_ink)[#(cat.category + ":")]],
      [#cat.items.join(", ")],
    )).flatten()
  )
}

#render-header(data)

#section-heading(labels.profile, top_space: 1.0em)
#data.profile_summary

#for sec in data.section_order {
  if sec == "experience" {
    render-experience(data.experiences)
  } else if sec == "projects" {
    render-projects(data.projects)
  } else if sec == "education" {
    render-education(data.education)
  } else if sec == "skills" {
    render-skills(data.skills)
  }
}

#if data.certifications.len() > 0 {
  section-heading(labels.certifications)
  for cert in data.certifications {
    list.item([#cert])
  }
}

#if data.languages_spoken.len() > 0 {
  section-heading(labels.languages)
  [#data.languages_spoken.join(sep)]
}
