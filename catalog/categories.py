"""Subject categories for a call: fixed by the adapter's declared remit, or classified by a separate LLM request
restricted to that remit.

An adapter's `fields` are the funder's remit, at the granularity that describes "anything the funder funds":
- one category: every call gets it, with no LLM request;
- several: the LLM picks within the broad fields they belong to, and the remit is used when the call names no
  narrower subject;
- none: the LLM picks from every category, and a call open to any subject gets none ("all fields").
"""
import hashlib
import json

from . import llm
from .models import Category

# OECD FORD scope notes, so the model maps "anthropology" or "pharmacology" by meaning, not by spelling.
NOTES = {
    'mathematics': 'pure and applied mathematics, statistics, probability',
    'computer-and-information-sciences': 'computer science, AI and machine learning, data science, information science, bioinformatics methods',
    'physical-sciences': 'physics, astronomy, astrophysics, space science, optics, nuclear, particle and condensed matter physics',
    'chemical-sciences': 'chemistry: organic, inorganic, physical, analytical, polymer, electrochemistry',
    'earth-and-related-environmental-sciences': 'geology, geophysics, meteorology, atmospheric and climate science, oceanography, hydrology, environmental science, polar science',
    'biological-sciences': 'life sciences, molecular and cell biology, biochemistry, genetics, microbiology, ecology, evolution, zoology, ornithology, botany and plant sciences, biodiversity and conservation biology',
    'other-natural-sciences': 'natural sciences fitting none of the above; rarely needed',
    'civil-engineering': 'civil, structural, construction, transport engineering, architecture engineering',
    'electrical-electronic-and-information-engineering': 'electrical and electronic engineering, semiconductors, VLSI, telecommunications, robotics, control and automation',
    'mechanical-engineering': 'mechanical, aerospace and aeronautical, automotive, manufacturing, thermal engineering',
    'chemical-engineering': 'chemical and process engineering, bioprocess scale-up',
    'materials-engineering': 'materials science, metallurgy, ceramics, composites, coatings, 2D materials',
    'medical-engineering': 'medical devices, biomedical engineering, medical imaging, diagnostic devices',
    'environmental-engineering': 'water and wastewater, waste management, pollution control, energy and fuels, renewable energy, remote sensing',
    'environmental-biotechnology': 'bioremediation, biofuels and bioenergy, environmental biotechnology',
    'industrial-biotechnology': 'biomanufacturing, bioprocessing, enzymes, fermentation, bio-based chemicals and biomaterials',
    'nanotechnology': 'nanoscience, nanomaterials, nanodevices',
    'other-engineering-and-technologies': 'engineering and technology fitting none of the above, eg: food technology; rarely needed',
    'basic-medicine': 'anatomy, physiology, human genetics, immunology, neuroscience, pharmacology and pharmacy, medicinal chemistry, toxicology, pathology, basic biomedical research',
    'clinical-medicine': 'clinical research and specialties: oncology, haematology, cardiology, psychiatry, surgery, paediatrics, dentistry, etc.',
    'health-sciences': 'public and global health, epidemiology, infectious disease control, health services and policy, nutrition, nursing, sports science, traditional and complementary medicine',
    'medical-biotechnology': 'biopharmaceuticals, vaccines, therapeutics and drug development, molecular diagnostics, stem cells, gene therapy',
    'other-medical-sciences': 'forensic science and medical fields fitting none of the above; rarely needed',
    'agriculture-forestry-and-fisheries': 'agronomy, crop science, horticulture, soil science, forestry, fisheries, aquaculture',
    'animal-and-dairy-science': 'animal husbandry, livestock, dairy, poultry',
    'veterinary-science': 'veterinary medicine and animal health',
    'agricultural-biotechnology': 'plant biotechnology, GM crops, molecular breeding, biofertilisers and biopesticides',
    'other-agricultural-sciences': 'food science, secondary agriculture and agricultural fields fitting none of the above',
    'psychology-and-cognitive-sciences': 'psychology, cognitive science',
    'economics-and-business': 'economics, finance, management, business',
    'education': 'education research, pedagogy',
    'sociology': 'sociology, social and cultural anthropology, demography, social work, gender studies',
    'law': 'law, legal studies, criminology',
    'political-science': 'political science, public administration, public policy, international relations',
    'social-and-economic-geography': 'human geography, urban and regional studies, planning',
    'media-and-communications': 'journalism, media and communication studies, library and information science',
    'other-social-sciences': 'interdisciplinary social science fitting none of the above; rarely needed',
    'history-and-archaeology': 'history, archaeology, history of science, heritage studies',
    'languages-and-literature': 'linguistics, languages, literature',
    'philosophy-ethics-and-religion': 'philosophy, ethics as a discipline, religious studies, theology',
    'arts': 'art history, visual and performing arts, music, film, design, museum studies',
    'other-humanities': 'humanities fitting none of the above; rarely needed',
}

PROMPT = '''You classify one research funding call into subject categories (OECD Fields of Research and Development).

Decide from what the call funds or who may apply: its stated subjects, thrust areas, eligible disciplines and degrees, and the products or technologies it supports. Ignore menus, other schemes on the page, the funder's general mission, and compliance text (ethics committees, animal or biosafety approvals).

- subjects: the subjects, disciplines or thrust areas the text states for this call, in its own words. Empty when it states none.
- categories: the categories that cover those subjects, chosen by meaning using the scope notes, never by similar names.
  - A broad field only when the call covers the whole of it (eg: "any branch of science"); otherwise its specific subfields. Never a broad field together with its own subfields.
  - Every category a stated subject needs and nothing more; never neighbouring fields.
  - Empty when the call states no subject or is open to every subject in the funder's remit.'''

VERSION = hashlib.sha256(('summary-only-v1' + PROMPT + json.dumps(NOTES, sort_keys=True)).encode()).hexdigest()[:12]
COLLAPSE = 4  # This many subfields of one broad field means the broad field.


def fixed(adapter, name):
    """The adapter's single remit category for a call, or None when the call needs classifying."""
    declared = adapter.fields_for(name)
    return list(declared) if len(declared) == 1 else None


def signature(adapter, name, model):
    """Changes whenever a stored classification is stale."""
    return f'{VERSION}:{model}:{",".join(adapter.fields_for(name))}'


def classify(settings, adapter, name, summary):
    """(categories, evidence record, usage). summary: the extracted excerpt, description and eligibility."""
    cats = {cat.slug: cat for cat in Category.objects.select_related('parent')}
    declared = [slug for slug in adapter.fields_for(name) if slug in cats]
    parent = {slug: cat.parent.slug if cat.parent_id else None for slug, cat in cats.items()}
    broad = {slug for slug, p in parent.items() if p is None}
    if declared:
        touched = {parent[slug] or slug for slug in declared}
        allowed = {slug for slug in cats if parent[slug] in touched} | (set(declared) & broad)
    else:
        allowed = set(cats)
    if not allowed:
        return [], None, {}
    tree = []
    for top in sorted(broad):
        subfields = sorted(slug for slug in allowed if parent[slug] == top)
        if top in allowed or subfields:
            tree.append(f'- {top}: {cats[top].name} (broad field)' if top in allowed else f'- {cats[top].name} (choose subfields)')
            tree += [f'  - {slug}: {cats[slug].name} — {NOTES.get(slug, "")}' for slug in subfields]
    tree = '\n'.join(tree)
    remit = '; '.join(cats[slug].name for slug in declared) or 'any subject'
    text = '\n\n'.join(filter(None, [
        f'Funder: {adapter.organization["name"]}\nFunder remit: {remit}\nCall: {name}', f'Categories:\n{tree}',
        'Call summary:\n' + '\n\n'.join(filter(None, (summary.get(k) for k in ('excerpt', 'description', 'eligibility_description')))),
        'Stated subjects:\n' + '; '.join(summary.get('subjects') or [])]))
    schema = {'type': 'object', 'additionalProperties': False, 'required': ['subjects', 'categories'], 'properties': {
        'subjects': {'type': 'array', 'items': {'type': 'string'}},
        'categories': {'type': 'array', 'items': {'type': 'string', 'enum': sorted(allowed)}}}}
    data, usage = llm.complete(settings.llm_provider, settings.llm_secret, settings.model, PROMPT, schema, text, cache=True, force=adapter.llm_only)
    chosen = [slug for slug in dict.fromkeys(data['categories']) if slug in allowed]
    tops = {slug for slug in chosen if slug in broad} | {
        top for top in broad & allowed if sum(parent[slug] == top for slug in chosen) >= COLLAPSE}
    result = sorted(tops | {slug for slug in chosen if parent[slug] not in tops}) or sorted(declared)
    record = {'value': result, 'subjects': data['subjects'], 'chosen': data['categories'],
              'version': signature(adapter, name, settings.model)}
    return result, record, usage
