"""Gene, ClinVar and SNP document summaries of E-utilities as Markdown.

Each renderer refuses (ValueError) an object that does not identify the record, so that the
page is read in the browser instead. Source: https://www.ncbi.nlm.nih.gov/books/NBK25499/
"""

from __future__ import annotations

from collections.abc import Mapping

from hearth.engine.adapters.json_values import items, mapping, records, text
from hearth.text.markdown_table import table

_Entry = Mapping[str, object]


def _labelled(*pairs: tuple[str, str]) -> str:
    return "\n".join(f"- {label}: {value}" for label, value in pairs if value)


def _blocks(*blocks: str) -> str:
    return "\n\n".join(filter(None, blocks))


def _under(heading: str, body: str) -> str:
    return f"## {heading}\n\n{body}" if body else ""


def _joined(value: object) -> str:
    return ", ".join(filter(None, map(text, items(value))))


def _position(entry: _Entry) -> str:
    """E-utilities counts gene positions from zero; a reverse-strand gene starts at the end."""
    accession = text(entry.get("chraccver"))
    start, stop = entry.get("chrstart"), entry.get("chrstop")
    if not accession or not isinstance(start, int) or not isinstance(stop, int):
        return ""
    strand = "reverse" if start > stop else "forward"
    return f"{accession}: {min(start, stop) + 1}..{max(start, stop) + 1}, {strand} strand"


def gene(entry: _Entry, uid: str) -> tuple[str, str]:
    symbol, name = text(entry.get("name")), text(entry.get("description"))
    if not symbol:
        raise ValueError("NCBI Gene returned no gene for this address")
    title = f"{symbol} - {name}" if name else symbol
    organism = mapping(entry.get("organism"))
    common = text(organism.get("commonname"))
    species = text(organism.get("scientificname")) + (f" ({common})" if common else "")
    if species and (taxid := text(organism.get("taxid"))):
        species += f", taxid {taxid}"
    place, chromosome = text(entry.get("maplocation")), text(entry.get("chromosome"))
    genomic = records(entry.get("genomicinfo"))
    current = text(entry.get("currentid"))
    facts = _labelled(
        ("Gene ID", uid),
        ("Replaced by Gene ID", "" if current in {"", "0", uid} else current),
        ("Official symbol", text(entry.get("nomenclaturesymbol"))),
        ("Full name", text(entry.get("nomenclaturename")) or name),
        ("Organism", species),
        ("Also known as", text(entry.get("otheraliases"))),
        ("Other designations", text(entry.get("otherdesignations")).replace("|", "; ")),
        ("Location", f"{place} (chromosome {chromosome})" if place and chromosome else place),
        ("Genomic position", "; ".join(filter(None, map(_position, genomic)))),
        ("Exon count", text(genomic[0].get("exoncount")) if genomic else ""),
        ("MIM", _joined(entry.get("mim"))),
    )
    return title, _blocks(facts, _under("Summary", text(entry.get("summary"))))


def _classification(entry: _Entry, key: str, heading: str) -> str:
    found = mapping(entry.get(key))
    verdict = text(found.get("description"))
    if not verdict:
        return ""
    evaluated = text(found.get("last_evaluated")).split(" ")[0]
    conditions = (text(trait.get("trait_name")) for trait in records(found.get("trait_set")))
    facts = _labelled(
        ("Review status", text(found.get("review_status"))),
        # The service writes year 1 for "never".
        ("Last evaluated", "" if evaluated.startswith("1/") else evaluated),
        ("Conditions", "; ".join(filter(None, conditions))),
    )
    return _under(heading, _blocks(verdict, facts))


def _locations(variation: _Entry) -> str:
    lines = []
    for place in records(variation.get("variation_loc")):
        assembly, start = text(place.get("assembly_name")), text(place.get("start"))
        stop = text(place.get("stop"))
        if assembly and start:
            span = start if stop in {"", start} else f"{start}-{stop}"
            lines.append(f"- {assembly} chr{text(place.get('chr'))}:{span}")
    return "\n".join(lines)


def _variation(variation: _Entry) -> str:
    frequencies = [
        f"{text(f.get('source'))}: {text(f.get('value'))}"
        for f in records(variation.get("allele_freq_set"))
    ]
    links = [
        f"{text(x.get('db_source'))} {text(x.get('db_id'))}"
        for x in records(variation.get("variation_xrefs"))
    ]
    facts = _labelled(
        ("Variation", text(variation.get("variation_name"))),
        ("cDNA change", text(variation.get("cdna_change"))),
        ("Canonical SPDI", text(variation.get("canonical_spdi"))),
        ("Allele frequency", "; ".join(frequencies)),
        ("Cross-references", "; ".join(links)),
    )
    return _blocks(facts, _locations(variation))


def clinvar(entry: _Entry, uid: str) -> tuple[str, str]:
    title = text(entry.get("title"))
    accession = text(entry.get("accession_version")) or text(entry.get("accession"))
    if not title or not accession:
        raise ValueError("ClinVar returned no variation for this address")
    genes = [
        f"{text(g.get('symbol'))} ({text(g.get('geneid'))})" for g in records(entry.get("genes"))
    ]
    facts = _labelled(
        ("Variation ID", uid),
        ("Accession", accession),
        ("Type", text(entry.get("obj_type"))),
        ("Genes", ", ".join(genes)),
        ("Protein change", text(entry.get("protein_change"))),
        ("Molecular consequence", _joined(entry.get("molecular_consequence_list"))),
    )
    submissions = mapping(entry.get("supporting_submissions"))
    counted = (
        f"Submissions: {len(items(submissions.get('scv')))} (SCV), "
        f"{len(items(submissions.get('rcv')))} condition records (RCV). "
        "This summary does not include each submitter's own entry."
    )
    body = _blocks(
        facts,
        _classification(entry, "germline_classification", "Germline classification"),
        _classification(entry, "clinical_impact_classification", "Clinical impact (somatic)"),
        _classification(entry, "oncogenicity_classification", "Oncogenicity"),
        _under(
            "Variant",
            _blocks(*(_variation(v) for v in records(entry.get("variation_set")))),
        ),
        counted if submissions else "",
    )
    return title, body


def _frequencies(value: object) -> str:
    rows = [["Study", "Allele", "Frequency", "Count"]]
    for entry in records(value):
        allele, _, rest = text(entry.get("freq")).partition("=")
        frequency, _, count = rest.partition("/")
        if study := text(entry.get("study")):
            rows.append([study, allele, frequency, count])
    return table(rows) if len(rows) > 1 else ""


def snp(entry: _Entry, uid: str) -> tuple[str, str]:
    found = text(entry.get("snp_id"))
    spdi, docsum = text(entry.get("spdi")), text(entry.get("docsum"))
    position = text(entry.get("chrpos"))
    if not found or not (position or spdi or docsum):
        raise ValueError("dbSNP returned no variant for this address")
    genes = [
        f"{text(g.get('name'))} ({text(g.get('gene_id'))})" for g in records(entry.get("genes"))
    ]
    names = docsum.partition("|")[0].removeprefix("HGVS=") if docsum.startswith("HGVS=") else ""
    facts = _labelled(
        ("Variant class", text(entry.get("snp_class"))),
        ("Position (GRCh38)", position),
        ("Position (previous assembly)", text(entry.get("chrpos_prev_assm"))),
        ("SPDI", spdi),
        ("Gene", ", ".join(genes)),
        ("Function class", text(entry.get("fxn_class")).replace(",", ", ")),
        ("Validated", text(entry.get("validated")).replace(",", ", ")),
        (
            "Clinical significance terms from submissions",
            text(entry.get("clinical_significance")).replace(",", ", "),
        ),
        ("Last updated", text(entry.get("updatedate"))),
        ("dbSNP build", text(entry.get("upd_build"))),
    )
    merged = "" if found == uid else f"rs{uid} was merged into rs{found}."
    body = _blocks(
        merged,
        facts,
        _under("Allele frequencies", _frequencies(entry.get("global_mafs"))),
        _under("HGVS names", "\n".join(f"- {name}" for name in names.split(",") if name)),
    )
    return f"rs{found}", body


RENDERERS = {"gene": gene, "clinvar": clinvar, "snp": snp}
