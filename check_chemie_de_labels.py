
#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Prüft entweder Artikel im Kategoriebaum [[Kategorie:Chemie]] oder Rotlinks
auf der Liste der fehlenden Substanzen auf ein deutsches Wikidata-Label.
Das Programm erstellt jeweils einen Wikitext-Bericht. Im Modus
--fehlende-substanzen können fehlende Labels nach Bestätigung ergänzt werden.

Kompatibel mit Pywikibot 11.6.x und Python 3.x.
Die Zielseite wird nur nach Bestätigung überschrieben.
"""

from collections import deque
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from html import escape
import argparse
import re
import time

import mwparserfromhell
import pywikibot
import requests


# ----------------------------------------------------------------------
# Einstellungen
# ----------------------------------------------------------------------

CATEGORY_TITLE = "Chemie"
MISSING_SUBSTANCES_PAGE_TITLE = (
    "Wikipedia:Redaktion Chemie/Fehlende Substanzen"
)
TARGET_PAGE_TITLE = "Benutzer:Rjh/Test5"

OUTPUT_FILE = Path(__file__).resolve().with_name(
    "fehlende_de_labels.wiki"
)

# Anzahl der Titel bzw. Q-IDs je API-Abfrage (maximal 50)
BATCH_SIZE = 50

# Wartezeit zwischen erfolgreichen Gruppenabfragen
PAUSE_SECONDS = 1.0

# Wartezeiten bei fehlgeschlagenen API-Abfragen
RETRY_WAIT_SECONDS = 60
MAX_RETRIES = 5
MAX_LABEL_EDIT_RETRIES = 5
WIKIDATA_API_URL = "https://www.wikidata.org/w/api.php"

# Fortschrittsanzeige
PROGRESS_EVERY = 500


# ----------------------------------------------------------------------
# Hilfsfunktionen
# ----------------------------------------------------------------------

def title_key(title):
    """Vergleichsschlüssel für Seitentitel."""
    return title.replace("_", " ").strip().casefold()


def chunks(items, size):
    """Teilt eine Liste in Gruppen auf."""
    for start in range(0, len(items), size):
        yield items[start:start + size]


def retry_after_seconds(value):
    """Parst den Retry-After-Header als Sekunden oder HTTP-Datum."""
    if not value:
        return None

    try:
        return max(0.0, float(value))
    except ValueError:
        pass

    try:
        retry_at = parsedate_to_datetime(value)
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        return max(
            0.0,
            (retry_at - datetime.now(timezone.utc)).total_seconds(),
        )
    except (TypeError, ValueError, OverflowError):
        return None


def api_request(site, params):
    """
    Führt eine API-Anfrage mit Wiederholungen aus.
    Bei Fehlern wird zunehmend länger gewartet.
    """
    last_error = None

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            request_params = dict(params)
            request_params.setdefault("maxlag", 5)

            return site.simple_request(**request_params).submit()

        except KeyboardInterrupt:
            raise

        except Exception as exc:
            last_error = exc

            if attempt < MAX_RETRIES:
                wait = RETRY_WAIT_SECONDS * attempt
                print(
                    f"API-Anfrage fehlgeschlagen "
                    f"(Versuch {attempt}/{MAX_RETRIES}): {exc}"
                )
                print(f"Warte {wait} Sekunden vor dem nächsten Versuch.")
                time.sleep(wait)

    raise RuntimeError(
        f"API-Anfrage nach {MAX_RETRIES} Versuchen fehlgeschlagen: "
        f"{last_error}"
    )


def wikidata_api_request(params):
    """Führt eine Anfrage an die Wikidata-API mit Wiederholungen aus."""
    last_error = None
    headers = {
        "User-Agent": "ChemoBot/1.0 (Wikidata label maintenance)"
    }

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            request_params = dict(params)
            request_params.setdefault("format", "json")
            request_params.setdefault("maxlag", 20)
            response = requests.get(
                WIKIDATA_API_URL,
                params=request_params,
                headers=headers,
                timeout=30,
            )
            response.raise_for_status()
            data = response.json()
            if "error" in data:
                api_error = data["error"]
                if (
                    isinstance(api_error, dict)
                    and api_error.get("code") == "maxlag"
                ):
                    last_error = RuntimeError(api_error)
                    if attempt < MAX_RETRIES:
                        try:
                            lag = float(api_error.get("lag", 0))
                        except (TypeError, ValueError):
                            lag = 0
                        wait = max(1, int(lag) + 2)
                        print(
                            f"Wikidata meldet maxlag ({lag:.1f} Sekunden); "
                            f"warte {wait} Sekunden vor dem nächsten Versuch."
                        )
                        time.sleep(wait)
                        continue
                    break
                raise RuntimeError(api_error)
            return data

        except KeyboardInterrupt:
            raise

        except Exception as exc:
            last_error = exc

            if attempt < MAX_RETRIES:
                response = getattr(exc, "response", None)
                status_code = getattr(response, "status_code", None)
                if status_code == 429:
                    retry_after = retry_after_seconds(
                        response.headers.get("Retry-After")
                    )
                    wait = (
                        retry_after
                        if retry_after is not None
                        else RETRY_WAIT_SECONDS * attempt
                    )
                    print(
                        f"Wikidata-API meldet HTTP 429 "
                        f"(Versuch {attempt}/{MAX_RETRIES})."
                    )
                else:
                    wait = RETRY_WAIT_SECONDS * attempt
                print(
                    f"Wikidata-API-Anfrage fehlgeschlagen "
                    f"(Versuch {attempt}/{MAX_RETRIES}): {exc}"
                )
                print(f"Warte {wait} Sekunden vor dem nächsten Versuch.")
                time.sleep(wait)

    raise RuntimeError(
        f"Wikidata-API-Anfrage nach {MAX_RETRIES} Versuchen fehlgeschlagen: "
        f"{last_error}"
    )


def collect_category_tree(site):
    """
    Sammelt alle Artikel im Kategoriebaum.
    Kategorien und Artikel werden dedupliziert.
    Die Weiterleitungen werden später gruppenweise herausgefiltert.
    """
    root = pywikibot.Category(site, CATEGORY_TITLE)
    queue = deque([root])

    seen_categories = set()
    seen_pages = {}
    errors = []

    categories_checked = 0

    while queue:
        category = queue.popleft()
        category_title = category.title(with_ns=True)
        category_key = title_key(category_title)

        if category_key in seen_categories:
            continue

        seen_categories.add(category_key)
        categories_checked += 1

        if categories_checked % 100 == 0 or categories_checked == 1:
            print(
                f"Kategorien besucht: {categories_checked}; "
                f"Artikel gefunden: {len(seen_pages)}"
            )

        try:
            for page in category.articles(namespaces=0):
                title = page.title(with_ns=False)
                key = title_key(title)

                if key not in seen_pages:
                    seen_pages[key] = title

        except KeyboardInterrupt:
            raise

        except Exception as exc:
            errors.append(
                (category_title, f"Artikel konnten nicht gelesen werden: {exc}")
            )
            pywikibot.error(
                f"Fehler beim Lesen von {category_title}: {exc}"
            )

        try:
            for subcategory in category.subcategories():
                subcategory_key = title_key(
                    subcategory.title(with_ns=True)
                )

                if subcategory_key not in seen_categories:
                    queue.append(subcategory)

        except KeyboardInterrupt:
            raise

        except Exception as exc:
            errors.append(
                (
                    category_title,
                    f"Unterkategorien konnten nicht gelesen werden: {exc}",
                )
            )
            pywikibot.error(
                f"Fehler bei Unterkategorien von {category_title}: {exc}"
            )

    return (
        sorted(seen_pages.values(), key=str.casefold),
        categories_checked,
        errors,
    )


def collect_missing_substance_entries(site):
    """Liest Rotlink-Titel, Anzeigenamen und Wikidata-Q-IDs aus der Liste."""
    page = pywikibot.Page(site, MISSING_SUBSTANCES_PAGE_TITLE)
    content = page.text
    section_start = content.find("== Chemikalien nach Funktion/Eigenschaft ==")
    if section_start < 0:
        raise ValueError(
            f"Listenabschnitt auf {MISSING_SUBSTANCES_PAGE_TITLE} nicht gefunden."
        )

    content = content[section_start:]
    entries = []
    seen_entries = set()

    for line in content.splitlines():
        for entry_text in re.split(r"\s+-\s*", line):
            wikicode = mwparserfromhell.parse(entry_text)
            links = list(wikicode.filter_wikilinks())
            if not links:
                continue

            qid = None
            title = None
            german_name = None
            for link in links:
                target = str(link.title).strip()
                qid_match = re.fullmatch(r":?d:(Q\d+)", target, re.IGNORECASE)
                if qid_match:
                    qid = qid_match.group(1).upper()
                    continue

                if title is None and not target.casefold().startswith(
                    ("wikipedia:", "kategorie:", "vorlage:", "datei:")
                ):
                    title = target.split("#", 1)[0].strip()
                    if link.text is not None:
                        german_name = (
                            mwparserfromhell.parse(str(link.text))
                            .strip_code()
                            .strip()
                        )
                    if not german_name:
                        german_name = title.replace("_", " ")

            if not title or not german_name:
                continue

            key = (title_key(title), qid)
            if key in seen_entries:
                continue
            seen_entries.add(key)
            entries.append((title, qid, german_name))

    if not entries:
        raise ValueError(
            f"Keine Rotlink-Einträge auf {MISSING_SUBSTANCES_PAGE_TITLE} gefunden."
        )

    return entries


def add_missing_german_labels(site, missing_labels, label_candidates):
    """Ergänzt eindeutige deutsche Labels, ohne vorhandene zu überschreiben."""
    missing_qids = {qid for _, qid in missing_labels}
    labels_to_add = {}
    errors = []

    for qid in sorted(missing_qids):
        candidates_by_key = {}
        for candidate in label_candidates.get(qid, []):
            candidate = candidate.strip()
            if candidate:
                candidates_by_key.setdefault(candidate.casefold(), candidate)

        if len(candidates_by_key) == 1:
            labels_to_add[qid] = next(iter(candidates_by_key.values()))
        elif len(candidates_by_key) > 1:
            message = (
                "Mehrere unterschiedliche Namen auf der Liste; "
                "deutsches Label wird nicht automatisch ergänzt."
            )
            errors.append((f"Wikidata:{qid}", message))
            pywikibot.error(f"{qid}: {message}")

    if not labels_to_add:
        return set(), 0, errors

    print(
        f"\nErgänze {len(labels_to_add)} eindeutige deutsche Labels "
        "auf Wikidata ..."
    )

    repository = None
    for attempt in range(1, MAX_LABEL_EDIT_RETRIES + 1):
        try:
            repository = site.data_repository()
            break
        except KeyboardInterrupt:
            raise
        except pywikibot.exceptions.MaxlagTimeoutError as exc:
            if attempt == MAX_LABEL_EDIT_RETRIES:
                message = (
                    "Wikidata-Repository konnte wegen Maxlag nach "
                    f"{MAX_LABEL_EDIT_RETRIES} Versuchen nicht initialisiert "
                    f"werden: {exc}"
                )
                errors.append(("Wikidata-Repository", message))
                pywikibot.error(message)
                return set(), 0, errors

            wait = RETRY_WAIT_SECONDS * attempt
            print(
                "Wikidata-Maxlag beim Initialisieren des Repositories; "
                f"weiterer Versuch in {wait} Sekunden "
                f"(Versuch {attempt + 1}/{MAX_LABEL_EDIT_RETRIES})."
            )
            time.sleep(wait)
        except Exception as exc:
            message = f"Wikidata-Repository konnte nicht initialisiert werden: {exc}"
            errors.append(("Wikidata-Repository", message))
            pywikibot.error(message)
            return set(), 0, errors

    resolved_qids = set()
    labels_added = 0

    for index, (qid, label) in enumerate(labels_to_add.items(), 1):
        for attempt in range(1, MAX_LABEL_EDIT_RETRIES + 1):
            try:
                item = pywikibot.ItemPage(repository, qid)
                item.get()
                if item.labels.get("de"):
                    print(
                        f"{index}/{len(labels_to_add)}: {qid} hat inzwischen "
                        "ein deutsches Label."
                    )
                    resolved_qids.add(qid)
                else:
                    item.editLabels(
                        {"de": label},
                        summary=(
                            "ChemoBot: Ergänze deutsches Label aus der Liste "
                            "fehlender Substanzen"
                        ),
                    )
                    print(
                        f"{index}/{len(labels_to_add)}: {qid} deutsches "
                        "Label ergänzt."
                    )
                    resolved_qids.add(qid)
                    labels_added += 1
                break

            except KeyboardInterrupt:
                raise
            except pywikibot.exceptions.MaxlagTimeoutError as exc:
                if attempt == MAX_LABEL_EDIT_RETRIES:
                    message = (
                        f"Maxlag: deutsches Label '{label}' konnte nach "
                        f"{MAX_LABEL_EDIT_RETRIES} zusätzlichen Versuchen "
                        f"nicht ergänzt werden: {exc}"
                    )
                    errors.append((f"Wikidata:{qid}", message))
                    pywikibot.error(f"{qid}: {message}")
                    break

                wait = RETRY_WAIT_SECONDS * attempt
                print(
                    f"{index}/{len(labels_to_add)}: Wikidata-Maxlag bei "
                    f"{qid}; weiterer Versuch in {wait} Sekunden "
                    f"(Versuch {attempt + 1}/{MAX_LABEL_EDIT_RETRIES})."
                )
                time.sleep(wait)

            except Exception as exc:
                message = (
                    f"Deutsches Label '{label}' konnte nicht ergänzt werden: "
                    f"{exc}"
                )
                errors.append((f"Wikidata:{qid}", message))
                pywikibot.error(f"{qid}: {message}")
                break

        if PAUSE_SECONDS:
            time.sleep(PAUSE_SECONDS)

    return resolved_qids, labels_added, errors


def query_page_items(site, titles):
    """
    Ermittelt für bis zu 50 Wikipedia-Seiten gleichzeitig:
    - ob die Seite eine Weiterleitung ist
    - die zugehörige Wikidata-Q-ID

    Verwendet die MediaWiki-API statt einzelner page.data_item()-Aufrufe.
    """
    result = {}

    for title_batch in chunks(titles, BATCH_SIZE):
        response = api_request(
            site,
            {
                "action": "query",
                "prop": "info|pageprops",
                "ppprop": "wikibase_item",
                "titles": "|".join(title_batch),
            },
        )

        query = response.get("query", {})
        pages = query.get("pages", {})

        for page_data in pages.values():
            title = page_data.get("title", "")
            key = title_key(title)

            if "redirect" in page_data:
                result[key] = {
                    "title": title,
                    "redirect": True,
                    "qid": None,
                }
                continue

            pageprops = page_data.get("pageprops", {})
            qid = pageprops.get("wikibase_item")

            result[key] = {
                "title": title,
                "redirect": False,
                "qid": qid,
            }

        print(
            f"Seitenzuordnung: {len(result)} von "
            f"{len(titles)} Titeln verarbeitet."
        )

        if PAUSE_SECONDS:
            time.sleep(PAUSE_SECONDS)

    return result


def query_german_labels(qids):
    """
    Holt deutsche Labels für bis zu 50 Wikidata-Objekte gleichzeitig.
    Liefert ein Dictionary Q-ID -> Label; fehlende Labels sind leere Strings.
    """
    labels_by_qid = {}

    unique_qids = sorted(set(qids))

    for qid_batch in chunks(unique_qids, BATCH_SIZE):
        response = wikidata_api_request(
            {
                "action": "wbgetentities",
                "ids": "|".join(qid_batch),
                "props": "labels",
                "languages": "de",
            },
        )

        entities = response.get("entities", {})

        for qid in qid_batch:
            entity = entities.get(qid, {})
            labels = entity.get("labels", {})
            german_label = labels.get("de", "")

            # Defensive Behandlung unterschiedlicher Datenformen
            if isinstance(german_label, dict):
                german_label = german_label.get("value", "")

            if not isinstance(german_label, str):
                german_label = ""

            labels_by_qid[qid] = german_label.strip()

        print(
            f"Wikidata-Labels: {len(labels_by_qid)} von "
            f"{len(unique_qids)} Objekten verarbeitet."
        )

        if PAUSE_SECONDS:
            time.sleep(PAUSE_SECONDS)

    return labels_by_qid


def make_wiki_link(title):
    """Erzeugt einen Wikilink für den Bericht."""
    return f"[[{title.replace('_', ' ')}]]"


def create_report(
    categories_checked,
    titles_found,
    checked,
    skipped_redirects,
    missing_label,
    no_item,
    errors,
    interrupted,
    report_title=None,
    entry_label="Artikel",
    labels_added=0,
):
    """Erzeugt den vollständigen Wikitext-Bericht."""
    status = "Abgebrochen (Teilergebnis)" if interrupted else "Vollständig"
    if report_title is None:
        report_title = (
            f"Bericht zur Prüfung des Kategoriebaums "
            f"[[:Kategorie:{CATEGORY_TITLE}]]"
        )

    lines = [
        "<!-- Automatisch erstellt; bitte vor einer Verwendung prüfen. -->",
        report_title,
        "",
        f"Status: {status}",
    ]

    if categories_checked:
        lines.append(f"Geprüfte Kategorien: {categories_checked}")

    lines.extend([
        f"Gefundene {entry_label}: {titles_found}",
        f"Geprüfte {entry_label}: {checked}",
        f"Übersprungene Weiterleitungen: {skipped_redirects}",
        f"{entry_label} ohne deutsches Wikidata-Label: {len(missing_label)}",
        f"{entry_label} ohne Wikidata-Objekt: {len(no_item)}",
    ])

    if entry_label == "Rotlinks":
        lines.append(
            f"Auf Wikidata ergänzte deutsche Labels: {labels_added}"
        )

    lines.extend([
        f"Fehler bei der Prüfung: {len(errors)}",
        "",
        f"== {entry_label} mit Wikidata-Objekt, aber ohne deutsches Label ==",
        "",
    ])

    for title, qid in sorted(
        missing_label, key=lambda row: row[0].casefold()
    ):
        lines.append(f"* {make_wiki_link(title)} – [[:d:{qid}|{qid}]]")

    lines.extend([
        "",
        f"== {entry_label} ohne zugeordnetes Wikidata-Objekt ==",
        "",
    ])

    for title in sorted(no_item, key=str.casefold):
        lines.append(f"* {make_wiki_link(title)}")

    lines.extend([
        "",
        "== Fehler bei der Prüfung ==",
        "",
    ])

    for title, message in sorted(
        errors, key=lambda row: row[0].casefold()
    ):
        clean_message = escape(" ".join(str(message).split()))
        lines.append(
            f"* {make_wiki_link(title)} – <code>{clean_message}</code>"
        )

    return "\n".join(lines) + "\n"


def save_and_publish(site, report_text):
    """Speichert den Bericht lokal und veröffentlicht ihn auf der Zielseite."""
    OUTPUT_FILE.write_text(report_text, encoding="utf-8")
    print(f"\nLokaler Bericht gespeichert: {OUTPUT_FILE}")

    target_page = pywikibot.Page(site, TARGET_PAGE_TITLE)
    target_page.text = report_text
    target_page.save(
        summary="Prüfbericht: fehlende deutsche Wikidata-Labels"
    )
    print(f"Bericht auf {target_page.title()} gespeichert.")


# ----------------------------------------------------------------------
# Hauptprogramm
# ----------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Prüft deutsche Wikidata-Labels für Chemie-Artikel oder Rotlinks."
    )
    parser.add_argument(
        "--fehlende-substanzen",
        action="store_true",
        help=(
            "Prüft die Rotlinks auf der Fehlende-Substanzen-Seite und ergänzt "
            "fehlende deutsche Wikidata-Labels aus den Listennamen."
        ),
    )
    args = parser.parse_args()

    site = pywikibot.Site("de", "wikipedia")

    categories_checked = 0
    titles = []
    errors = []

    page_items = {}
    labels_by_qid = {}
    qid_to_titles = {}
    qid_to_label_candidates = {}

    missing_label = []
    no_item = []
    labels_added = 0

    checked = 0
    skipped_redirects = 0
    interrupted = False

    if args.fehlende_substanzen:
        report_title = (
            "Bericht zur Prüfung der Rotlinks auf "
            f"[[{MISSING_SUBSTANCES_PAGE_TITLE}]]"
        )
        entry_label = "Rotlinks"
        try:
            print(
                f"Lese Rotlinks und Wikidata-IDs von "
                f"{MISSING_SUBSTANCES_PAGE_TITLE} ..."
            )
            entries = collect_missing_substance_entries(site)
            titles = [title for title, _, _ in entries]
            for title, qid, german_name in entries:
                if qid:
                    qid_to_titles.setdefault(qid, []).append(title)
                    qid_to_label_candidates.setdefault(qid, []).append(
                        german_name
                    )
                else:
                    no_item.append(title)
            checked = len(titles)
        except KeyboardInterrupt:
            interrupted = True
            print("\nCtrl+C: Lesen der Rotlink-Liste abgebrochen.")
        except Exception as exc:
            errors.append((MISSING_SUBSTANCES_PAGE_TITLE, str(exc)))
            pywikibot.error(f"Rotlink-Liste konnte nicht gelesen werden: {exc}")
    else:
        report_title = None
        entry_label = "Artikel"
        try:
            print(f"Starte Prüfung ab Kategorie:{CATEGORY_TITLE}")
            print("Sammle Artikel und Unterkategorien ...")

            titles, categories_checked, crawl_errors = collect_category_tree(
                site
            )
            errors.extend(crawl_errors)

        except KeyboardInterrupt:
            interrupted = True
            print("\nCtrl+C: Kategorie-Durchlauf abgebrochen.")
            print("Die bis dahin gesammelten Artikel werden weiter ausgewertet.")

    # Artikel gruppenweise auf Weiterleitungen und Wikidata-IDs prüfen.
    if not args.fehlende_substanzen:
        try:
            print(f"\nInsgesamt gesammelt: {len(titles)} Artikel.")

            page_items = query_page_items(site, titles)

        except KeyboardInterrupt:
            interrupted = True
            print("\nCtrl+C: Abbruch bei der Seitenzuordnung.")
        except Exception as exc:
            errors.append(("Seitenzuordnung", str(exc)))
            pywikibot.error(f"Seitenzuordnung fehlgeschlagen: {exc}")

    # Ergebnisse der Seitenzuordnung auswerten.
    if not args.fehlende_substanzen:
        for title in titles:
            key = title_key(title)
            info = page_items.get(key)

            if info is None:
                errors.append((title, "Keine Antwort bei der Seitenzuordnung"))
                continue

            if info["redirect"]:
                skipped_redirects += 1
                continue

            checked += 1
            qid = info["qid"]

            if not qid:
                no_item.append(title)
            else:
                qid_to_titles.setdefault(qid, []).append(title)

            if checked % PROGRESS_EVERY == 0:
                print(
                    f"Ausgewertet: {checked}; "
                    f"Weiterleitungen übersprungen: {skipped_redirects}; "
                    f"ohne Wikidata-Objekt: {len(no_item)}"
                )

    # Deutsche Labels für alle Q-IDs gruppenweise abrufen.
    try:
        if qid_to_titles:
            print(
                f"\nRufe deutsche Labels für "
                f"{len(qid_to_titles)} Wikidata-Objekte ab ..."
            )

            labels_by_qid = query_german_labels(
                list(qid_to_titles.keys())
            )

            for qid, article_titles in qid_to_titles.items():
                if not labels_by_qid.get(qid, "").strip():
                    for title in article_titles:
                        missing_label.append((title, qid))
                        print(
                            f"FEHLENDES DE-LABEL: [[{title}]] "
                            f"(Wikidata: {qid})",
                            flush=True
                        )

    except KeyboardInterrupt:
        interrupted = True
        print("\nCtrl+C: Label-Abfrage abgebrochen.")
        print("Es werden nur bereits ermittelte Labels ausgewertet.")

        # Noch nicht abgefragte Q-IDs nicht fälschlich als fehlend melden.
        processed_qids = set(labels_by_qid)

        for qid, article_titles in qid_to_titles.items():
            if qid not in processed_qids:
                continue
            if not labels_by_qid.get(qid, "").strip():
                for title in article_titles:
                    missing_label.append((title, qid))

    except Exception as exc:
        errors.append(("Wikidata-Labels", str(exc)))
        pywikibot.error(f"Label-Abfrage fehlgeschlagen: {exc}")

        # Nur tatsächlich abgefragte Q-IDs auswerten.
        for qid, article_titles in qid_to_titles.items():
            if qid in labels_by_qid and not labels_by_qid[qid]:
                for title in article_titles:
                    missing_label.append((title, qid))

    if args.fehlende_substanzen and missing_label and not interrupted:
        resolved_qids, labels_added, label_errors = add_missing_german_labels(
            site,
            missing_label,
            qid_to_label_candidates,
        )
        errors.extend(label_errors)
        if resolved_qids:
            missing_label = [
                (title, qid)
                for title, qid in missing_label
                if qid not in resolved_qids
            ]

    report_text = create_report(
        categories_checked=categories_checked,
        titles_found=len(titles),
        checked=checked,
        skipped_redirects=skipped_redirects,
        missing_label=missing_label,
        no_item=no_item,
        errors=errors,
        interrupted=interrupted,
        report_title=report_title,
        entry_label=entry_label,
        labels_added=labels_added,
    )

    print("\nPrüfung beendet.")
    if not args.fehlende_substanzen:
        print(f"Kategorien: {categories_checked}")
    print(f"Gesammelte {entry_label}: {len(titles)}")
    print(f"Übersprungene Weiterleitungen: {skipped_redirects}")
    print(f"{entry_label} ohne deutsches Label: {len(missing_label)}")
    if args.fehlende_substanzen:
        print(f"Auf Wikidata ergänzte deutsche Labels: {labels_added}")
    print(f"{entry_label} ohne Wikidata-Objekt: {len(no_item)}")
    print(f"Fehler: {len(errors)}")

    try:
        save_and_publish(site, report_text)
    except KeyboardInterrupt:
        print(
            "\nCtrl+C: Veröffentlichung abgebrochen. "
            "Der lokale Bericht wurde, sofern bereits gespeichert, beibehalten."
        )
    except Exception as exc:
        pywikibot.error(f"Speichern/Veröffentlichen fehlgeschlagen: {exc}")
        print(f"Der lokale Bericht ist unter {OUTPUT_FILE} gespeichert.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nProgramm durch Ctrl+C beendet.")
