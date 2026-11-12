"""
Generates a tailored resume PDF using Jinja2 (HTML templating) + xhtml2pdf
(HTML -> PDF). Visual style is deliberately matched to Aditya's original
Aditya_AIML.pdf format: centered header, bold uppercase section headers with
a thin rule, professional summary up top, then skills/experience/projects/education.
"""
import os
import uuid

from jinja2 import Environment, select_autoescape
from xhtml2pdf import pisa

from app.applying.candidate import get_candidate
from app.matching.scorer import load_resume_master

OUTPUT_DIR = "generated_resumes"

TEMPLATE = """
<html>
<head>
<style>
  @page { size: A4; margin: 1.4cm 1.6cm; }
  body { font-family: Helvetica, Arial, sans-serif; font-size: 9.5pt; color: #111; line-height: 1.35; }

  .header { text-align: center; margin-bottom: 8px; }
  .name { font-size: 17pt; font-weight: bold; margin: 0; }
  .contact { font-size: 9pt; color: #333; margin-top: 2px; }

  h2 { font-size: 10.5pt; font-weight: bold; text-transform: uppercase;
       border-bottom: 0.75pt solid #000; padding-bottom: 1px;
       margin-top: 10px; margin-bottom: 5px; letter-spacing: 0.3px; }

  .summary { margin-bottom: 4px; }

  .skills-line { margin-bottom: 3px; }
  .skills-label { font-weight: bold; }

  .entry-row { margin-top: 4px; }
  .entry-title { font-weight: bold; }
  .entry-link { font-weight: normal; font-size: 8.7pt; color: #333; }
  .entry-duration { float: right; font-size: 9pt; font-style: italic; color: #333; }

  ul { margin: 2px 0 6px 0; padding-left: 14px; }
  li { margin-bottom: 2px; }

  .edu-line { margin-bottom: 1px; }
</style>
</head>
<body>
  <div class="header">
    <p class="name">{{ candidate.name }}</p>
    <p class="contact">{{ contact_line }}</p>
  </div>

  {% if summary %}
  <h2>Professional Summary</h2>
  <p class="summary">{{ summary }}</p>
  {% endif %}

  <h2>Technical Skills</h2>
  <div class="skills-line"><span class="skills-label">Languages:</span> {{ skills.languages | join(', ') }}</div>
  <div class="skills-line"><span class="skills-label">AI/ML:</span> {{ skills.ai_ml | join(', ') }}</div>
  <div class="skills-line"><span class="skills-label">Backend:</span> {{ skills.backend | join(', ') }}</div>
  <div class="skills-line"><span class="skills-label">Databases:</span> {{ skills.databases | join(', ') }}</div>
  <div class="skills-line"><span class="skills-label">LLM Providers:</span> {{ skills.llm_providers | join(', ') }}</div>

  {% if experience %}
  <h2>Experience</h2>
  {% for entry in experience %}
    <div class="entry-row">
      <span class="entry-title">{{ entry.title }}</span>
      {% if entry.duration %}<span class="entry-duration">{{ entry.duration }}</span>{% endif %}
    </div>
    <ul>
      {% for bullet in entry.bullets %}
        <li>{{ rewritten.get(bullet.id, bullet.text) }}</li>
      {% endfor %}
    </ul>
  {% endfor %}
  {% endif %}

  {% if personal_projects %}
  <h2>Projects</h2>
  {% for entry in personal_projects %}
    <div class="entry-row">
      <span class="entry-title">{{ entry.title }}</span>
      {% if entry.github %}<span class="entry-link"> | {{ entry.github }}</span>{% endif %}
    </div>
    <ul>
      {% for bullet in entry.bullets %}
        <li>{{ rewritten.get(bullet.id, bullet.text) }}</li>
      {% endfor %}
    </ul>
  {% endfor %}
  {% endif %}

  {% if academic_projects %}
  <h2>Academic Project</h2>
  {% for entry in academic_projects %}
    <div class="entry-row"><span class="entry-title">{{ entry.title }}</span></div>
    <ul>
      {% for bullet in entry.bullets %}
        <li>{{ rewritten.get(bullet.id, bullet.text) }}</li>
      {% endfor %}
    </ul>
  {% endfor %}
  {% endif %}

  <h2>Education</h2>
  <div class="edu-line">{{ candidate.education.degree }}, {{ candidate.education.institution }}</div>
  <div class="edu-line">CGPA: {{ candidate.education.cgpa }} | Expected Graduation: {{ candidate.education.expected_graduation }}</div>
</body>
</html>
"""

DEFAULT_SUMMARY = (
    "AI/ML engineer focused on building LLM-powered systems, including retrieval-augmented "
    "generation and multi-agent architectures. Interested in designing intelligent systems with "
    "memory, reasoning, and real-world impact, with hands-on experience deploying NLP and "
    "generative AI applications end-to-end."
)


# xhtml2pdf's built-in Helvetica only covers cp1252; anything else (e.g. the
# arrows in "Planner -> Researcher") renders as a blank box in the resume.
_GLYPH_FALLBACKS = {
    "→": "->", "←": "<-", "⇒": "=>", "↔": "<->",
    "≥": ">=", "≤": "<=", "≈": "~", "×": "x",
    "‑": "-", "−": "-", " ": " ", "​": "",
}


def _pdf_safe(html: str) -> str:
    out = []
    for ch in html:
        if ch in _GLYPH_FALLBACKS:
            out.append(_GLYPH_FALLBACKS[ch])
            continue
        try:
            ch.encode("cp1252")
            out.append(ch)
        except UnicodeEncodeError:
            out.append("?")
    return "".join(out)


def generate_resume_pdf(selected_sections: dict, rewritten_map: dict, output_path: str | None = None) -> str:
    """
    selected_sections: output of bullet_selector.select_bullets_for_job()
    rewritten_map: output of llm_rewriter.rewrite_bullets() (bullet_id -> rewritten text)

    Returns the filesystem path to the generated PDF.
    """
    master = load_resume_master()
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    if not output_path:
        output_path = os.path.join(OUTPUT_DIR, f"resume_{uuid.uuid4().hex[:10]}.pdf")

    # Autoescape: bullet text (LLM output) can contain '&' or '<', which would
    # otherwise be parsed as markup and break or corrupt the PDF.
    template = Environment(autoescape=select_autoescape(default_for_string=True)).from_string(TEMPLATE)
    candidate = get_candidate()
    # Email + only real URLs: a placeholder like linkedin="LinkedIn" must not end up on the resume.
    contact_line = " | ".join(p for p in (candidate.email, candidate.phone, candidate.github, candidate.linkedin) if p)
    html = template.render(
        candidate=master["candidate"],
        contact_line=contact_line,
        skills=master["skill_taxonomy"],
        summary=master.get("professional_summary", DEFAULT_SUMMARY),
        experience=selected_sections.get("experience", []),
        personal_projects=selected_sections.get("personal_projects", []),
        academic_projects=selected_sections.get("academic_projects", []),
        rewritten=rewritten_map,
    )

    with open(output_path, "wb") as out_file:
        result = pisa.CreatePDF(_pdf_safe(html), dest=out_file)

    if result.err:
        raise RuntimeError(f"PDF generation failed with {result.err} error(s)")

    return output_path
