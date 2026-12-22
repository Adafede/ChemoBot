import pywikibot
import re
import time
import mwparserfromhell
from collections import defaultdict
from pywikibot import pagegenerators
import random
from pywikibot.data.sparql import SparqlQuery

unknown_wikidata = "Q000000"
unknown_cas = "-"

def load_cas_numbers(filename, unique=True):
    """
    Liest eine Textdatei und extrahiert alle CAS-Nummern.

    Args:
        filename (str): Pfad zur Textdatei
        unique (bool): True → Duplikate entfernen

    Returns:
        list[str]: Liste gefundener CAS-Nummern
    """
    
    print(f"Lade CAS aus {filename}")
    
    cas_pattern = re.compile(r"\b\d{2,7}-\d{2}-\d\b")

    found = []

    with open(filename, "r", encoding="utf-8") as f:
        for line in f:
            found.extend(cas_pattern.findall(line))
            
    ret = sorted(set(found)) if unique else found

    print(f"{len(ret)} CAS Nummern gefunden")

    return ret


def get_missing_substances(site, page_title):
    """Extrahiert die Liste der fehlenden Substanzen von der Wikipedia-Seite."""
    page = pywikibot.Page(site, page_title)
    content = page.text

    matches = re.findall(r'\[\[([^|\]]+)[^\]]*\]\] \((.*?)\)', content)

    substances = []
    for name, bracket_content in matches:
        wikidata_match = re.search(r'\[\[:d:(Q\d+)', bracket_content)
        wikidata_id = wikidata_match.group(1) if wikidata_match else unknown_wikidata
        # print(bracket_content)
        cas_match = re.search(r'(\d+-\d+-\d)', bracket_content)
        cas_nr = cas_match.group(1) if cas_match else unknown_cas
        # print(bracket_content, wikidata_match)
        substances.append((name, wikidata_id, cas_nr))

    # Einträge ohne Klammer
    matches = re.findall(r'\[\[([^|\]]+)[^\]]*\]\] -', content)
    for name in matches:
        cas_match = re.search(r'\d+-\d+-\d', bracket_content)
        cas_nr = cas_match.group(1) if cas_match else unknown_cas
        substances.append((name, unknown_wikidata, cas_nr))
    # print(substances)
    return substances

def get_qids_by_cas(repo, cas_number, retries=10, delay=5):
    sparql = f"""
    SELECT ?item WHERE {{
      ?item wdt:P231 "{cas_number}".
    }}
    """

    for attempt in range(1, retries + 1):
        try:
            return sorted([
                item.id
                for item in pagegenerators.WikidataSPARQLPageGenerator(
                    sparql, site=repo
                )
            ])
        except Exception as e:
            if attempt >= retries:
                raise  # letzte Exception weiterreichen

            pywikibot.warning(
                f"SPARQL fehlgeschlagen für CAS {cas_number} "
                f"(Versuch {attempt}/{retries}): {e}"
            )
            time.sleep(delay*attempt)

    print(f"max attempts reached for {cas_number}")
    return []  # wird praktisch nie erreicht


def getWikidataItem(repo, wikidata_id, max_retries=3, wait_seconds=60):
    for attempt in range(1, max_retries + 1):
        try:
            item = pywikibot.ItemPage(repo, wikidata_id)

            # Redirects auflösen (kann mehrfach verschachtelt sein)
            while item.isRedirectPage():
                item = pywikibot.ItemPage(repo, item.getRedirectTarget().title())

            item.get()
            return item  # Erfolg

        except Exception as e:
            print(f"Fehler bei {wikidata_id} (Versuch {attempt}/{max_retries}): {e}")

            if attempt < max_retries:
                print(f"Warte {wait_seconds} Sekunden vor erneutem Versuch...")
                time.sleep(wait_seconds)
            else:
                print(f"Endgültig fehlgeschlagen: {wikidata_id}")
                return None
            
def count_incoming_links(site, title):
    """Zählt die Anzahl der eingehenden Links auf eine Seite in der Wikipedia."""
    page = pywikibot.Page(site, title)
    return len(list(page.backlinks(namespaces=[0])))  # Nur Artikel-Namensraum

def count_links_via_templates(site, target_title, namespaces=[0]):
    """
    Zählt, wie viele Links auf `target_title` direkt im Wikitext vorkommen
    und wie viele über Vorlagen erzeugt werden.

    Args:
        site (pywikibot.Site): Wikipedia-Site, z. B. Site("de", "wikipedia")
        target_title (str): Titel der Zielseite, z. B. "Berlin"
        namespaces (list): Liste von Namespaces, in denen gesucht werden soll (Standard: [0] = Artikel)

    Returns:
        dict: {"direct": int, "template": int, "total": int}
    """
    target_page = pywikibot.Page(site, target_title)
    refs = list(target_page.getReferences(only_template_inclusion=False, namespaces=namespaces))

    direct_count = 0
    template_count = 0

    for page in refs:
        try:
            # Roh-Wikitext
            raw = page.text
            wikicode_raw = mwparserfromhell.parse(raw)
            raw_links = {str(link.title) for link in wikicode_raw.filter_wikilinks()}

            # Expandierter Text (inkl. Vorlagen)
            expanded = page.expand_text()
            wikicode_expanded = mwparserfromhell.parse(expanded)
            expanded_links = {str(link.title) for link in wikicode_expanded.filter_wikilinks()}

            # Entscheidung: direkt oder via Vorlage?
            if target_title in expanded_links:
                if target_title in raw_links:
                    direct_count += 1
                else:
                    template_count += 1

        except Exception as e:
            print(f"Fehler bei {page.title()}: {e}")

    return {
        "direct": direct_count,
        "template": template_count,
        "total": direct_count + template_count,
    }


def has_german_wikipedia_link(site, item):
    
    if item:
        german_page = item.sitelinks.get('dewiki', None)
        return {
            "has_german_wikipedia_link": german_page is not None,
            "german_page_name": german_page.title if german_page else ""
            }
    else:
        return {"has_german_wikipedia_link": False, "german_page_name":""}

def count_wikipedia_languages(site, item):

    if item:
        # Filtere nur Wikipedia-Sprachlinks (die Endung '.wikipedia.org' haben)

        language_count = len(item.sitelinks)  # Anzahl der Sprachlinks zählen
        # print(f"{wikidata_id} hat {language_count} Links zu Wikipedia-Artikeln.")
 
        wikipedia_links = [site for site in item.sitelinks if (site.endswith('wiki') and not site == "commonswiki" )]
        language_count = len(wikipedia_links)  # Anzahl der Wikipedia-Sprachlinks

        # print(f"{wikidata_id} hat Wikipedia-Artikel in {language_count} Sprachen.")
        return language_count
    else:
        return -1



def get_cas_rejection_reason(qid):
    try:
        site = pywikibot.Site("wikidata", "wikidata")
        repo = site.data_repository()

        item = pywikibot.ItemPage(repo, qid)
        item.get()

        reasons = []

        if "P231" not in item.claims:
            return ""

        for claim in item.claims["P231"]:
            if claim.rank == "deprecated":
                cas = claim.getTarget()

                if "P2241" in claim.qualifiers:
                    for q in claim.qualifiers["P2241"]:
                        reason_item = q.getTarget()
                        reason_item.get()
                        label = reason_item.labels.get("de") or reason_item.labels.get("en") or reason_item.id
                        reasons.append(f"{cas}: {label}")
                else:
                    reasons.append(f"{cas}: kein Grund angegeben")

        # doppelte Gründe entfernen
        reasons = list(dict.fromkeys(reasons))

        return "; ".join(reasons)
    except Exception as e:
        print(f"Fehler bei {qid}: {e}")
        return ""
    
    
def update_wikipedia_page(site, results):
    page = pywikibot.Page(site, "Wikipedia:Redaktion Chemie/Fehlende Substanzen/Zusatzinformationen")
    # page = pywikibot.Page(site, "Benutzer:ChemoBot/Tests/Zusatzinformationen")
    content = page.text
    
    counter = 1
    
    GESTIS_List = load_cas_numbers("GESTIS.txt")    
    EPA_HPV = load_cas_numbers("EPA_HPV.txt")
    OECD_HPV = load_cas_numbers("OECD_HPV.txt")
    
    # Trenne den vorhandenen Inhalt in den Teil vor "Zusatzinformationen" und den Rest
    match = re.search(r'(^.*?)(=+\s*Zusatzinformationen\s*=+)', content, re.DOTALL)
    pre_text = match.group(1).strip() if match else ""
    warning_entries = []
    list_entries = {}
    last_links = 100000
    
    for wikidata, data in results.items():
        warning = False
        german_text = ""
        fetch_failed = data.get("fetch_failed", False)
        if data["has_german"]:
            warning = True
            page2 = pywikibot.Page(site, data["german_name"])
            if page2.isRedirectPage():
                german_text = f"(dabei auch anderer Artikel [[{data["german_name"]}]] (Weiterleitung auf [[{page2.getRedirectTarget().title()}]]) in Deutsch) "
            else:
                german_text = f"(dabei auch anderer Artikel [[{data["german_name"]}]] in Deutsch) "  
        cas_nr = data["cas_nr"]
        langs_count = data['langs']
        wikidata_text = ""
        if fetch_failed:
            wikidata_text = f"und '''Wikidata-Abfrage für [[:d:{wikidata}|{wikidata}]] fehlgeschlagen'''"
        elif langs_count == -1: 
            warning = True
            name=data["substances"][0]
            name = name.replace(" ", "%20")
            if len(cas_nr)>1:
                wikidata_text = f"und '''kein [//tools.wmflabs.org/wikidata-todo/resolver.php?prop=231&value={cas_nr} Wikidata]-Eintrag''' ([https://www.wikidata.org/wiki/Special:NewItem?uselang=de&label={name}&description=chemische%20Verbindung Neu anlegen]) vorhanden"
                # print(wikidata_text)
            else:
                wikidata_text = f"und '''kein [[:d:{wikidata}|Wikidata-Eintrag]]''' ([https://www.wikidata.org/wiki/Special:NewItem?uselang=de&label={name}&description=chemische%20Verbindung Neu anlegen]) vorhanden"
        else:
            wikidata_text = f"und in [[:d:{wikidata}|{langs_count}]] anderen Sprachen {german_text}vorhanden"
        
        if len(cas_nr)>1:
            AddOn = ""
            if cas_nr in GESTIS_List:
                AddOn += ", in GESTIS"
            if cas_nr in EPA_HPV:
                AddOn += ", in EPA_HPV"
            if cas_nr in OECD_HPV:
                AddOn += ", in OECD_HPV"
            cas_nrs = data['cas_nrs']
            qids =  data['qids']
            
            if not fetch_failed:
                if qids:
                   if wikidata in qids:
                       if len(qids) > 1:
                          qids.remove(wikidata) 
                          links = ", ".join(f"[[:d:{qid}]]" for qid in qids)
                          AddOn += f", WD-Fehler (zusätzlich weitere Wikidata Elemente mit der angegeben CAS vorhanden: {links})"
                          warning = True
                   else:
                       if len(qids) > 1:
                          links = ", ".join(f"[[:d:{qid}]]" for qid in qids)
                          AddOn += f", CAS-Wikidata-Zuordnungsfehler und WD-Fehler (mehrere andere Wikidata Elemente ({links}) mit angegebener CAS vorhanden, aber nicht im angegebenen Wikidata Element)"
                          warning = True
                       else:
                          links = ", ".join(f"[[:d:{qid}]]" for qid in qids)
                          AddOn += f", CAS-Wikidata-Zuordnungsfehler (CAS Nummer in einem anderem Wikidata Element {links} vorhanden, aber nicht im angegebenen Wikidata Element)"
                          warning = True
                       if cas_nr in cas_nrs:
                          reason = get_cas_rejection_reason(wikidata)
                          if reason:
                             AddOn += f", CAS {cas_nr} in angebenem Wikidata Element wurde abgelehnt wegen: {reason}"
                else:
                    if cas_nr in cas_nrs:
                        print(f"cas {cas_nr} in cas nummers {cas_nrs}, but qids empty !!!")
                        reason = get_cas_rejection_reason(wikidata)
                        if reason:
                            warning = True
                            AddOn += f", CAS {cas_nr} in angebenem Wikidata Element wurde abgelehnt wegen: {reason}"
                    else:
                        warning = True
                        if cas_nrs: # {{CASRN|"+cas_nr+"}}
                            links = ", ".join(f"{{{{CASRN|{cas}}}}}" for cas in cas_nrs)
                            AddOn += f", WD-Fehler (CAS Nummer in keinem Wikidata Element, auch nicht im angegeben, aber andere CAS Nummer(n) {links} im angegeben Wikidata Eintrag)"
                            reason = get_cas_rejection_reason(wikidata)
                            if reason:
                                AddOn += f", CAS {cas_nr} in angebenem Wikidata Element wurde abgelehnt wegen: {reason}"
                        else:
                            AddOn += f", WD-Fehler (CAS Nummer in keinem Wikidata Element, auch nicht im angegeben)"
            
            cas_nr = "{{CASRN|"+cas_nr+"}}" + AddOn

        suspicious_instances = list(dict.fromkeys(data['suspicious_instances']))
        suspicious_instances_text = "".join(
            s if s.startswith(", ") else f", {s}" for s in suspicious_instances
        )
        if suspicious_instances_text:
            cas_nr += suspicious_instances_text
            if not fetch_failed:
                warning = True

        new_line = ""        
        if len(data["substances"]) == 1:
            substance = data["substances"][0]
            links = data['links'][0]
            template_links = data['template_links'][0]
            searchcount = data['searchcount'][0]
            page2 = pywikibot.Page(site, substance)
                                   
            if page2.exists() and page2.isRedirectPage():
                new_line = f"* [[Spezial:Linkliste/{substance}|{links}]] Link(s) {"" if template_links == 0 else f"(davon {template_links} aus Vorlagen) "}auf und [https://de.wikipedia.org/w/index.php?search=%22{substance.replace(" ", "%20")}%22&ns0=1 {searchcount}] Suchtreffer {wikidata_text} für [[{substance}]] (Weiterleitung auf [[{page2.getRedirectTarget().title()}]]), CAS:{cas_nr}\n"            
            else:
                new_line = f"* [[Spezial:Linkliste/{substance}|{links}]] Link(s) {"" if template_links == 0 else f"(davon {template_links} aus Vorlagen) "}auf und [https://de.wikipedia.org/w/index.php?search=%22{substance.replace(" ", "%20")}%22&ns0=1 {searchcount}] Suchtreffer {wikidata_text} für [[{substance}]], CAS:{cas_nr}\n"
        else:
            # print(data["substances"])
            substance_list = ""
            linklist_list = ""
            count = 0
            for s in data["substances"]:
                page2 = pywikibot.Page(site, s)
                if page2.exists() and page2.isRedirectPage():
                    substance_list += f"[[{s}]] (Weiterleitung auf [[{page2.getRedirectTarget().title()}]])/"                
                else:
                    substance_list += f"[[{s}]]/"
                links = f"{data['links'][count]}"
                linklist_list += f"[[Spezial:Linkliste/{s}|{links}]]+"
                count += 1
            
            template_links = sum(data['template_links'])
            new_line = f"* {sum(data['links'])} ({linklist_list.rstrip("+")}) Link(s) {"" if template_links == 0 else f"(davon {template_links} aus Vorlagen) "}auf und [https://de.wikipedia.org/w/index.php?search=%22{data["substances"][0].replace(" ", "%20")}%22&ns0=1 {sum(data['searchcount'])}] Suchtreffer {wikidata_text} für {substance_list.rstrip("/")}, CAS:{cas_nr}\n"
        
        if warning:
            warning_entries.append(new_line)
        else:
            link_count = links if len(data["substances"]) == 1 else sum(data["links"])
            link_count -= template_links
            list_entries.setdefault(link_count, []).append(new_line)        

        print(f"{counter}/{len(results.items())} {data["substances"][0]}")
        counter += 1

    new_content = f"{pre_text}\n\n= Zusatzinformationen =\n"

    # Warnungen
    if warning_entries:
        new_content += f"\n== Warnungen ({len(warning_entries)}) ==\n\n"
        new_content += "".join(warning_entries)

    # Liste
    new_content += "\n== Liste ==\n"

    for link_count in sorted(list_entries.keys(), reverse=True):

        entries = list_entries[link_count]

        new_content += f"\n\n=== {link_count} Links ({len(entries)}) ===\n"

        for line in entries:
            new_content += line

    page.text = new_content
    #print(new_content)
    page.save(summary=f"Automatische Aktualisierung der Zusatzinformationen für {len(results)} Seiten")


def human_readable_time_difference(start_time, end_time):
    """
    Gibt die Zeitdifferenz zwischen zwei datetime-Objekten in menschlich lesbarer Form zurück.

    :param start_time: Das Start-datetime-Objekt.
    :param end_time: Das End-datetime-Objekt.
    :return: Ein String, der die Zeitdifferenz in einer lesbaren Form darstellt.
    """
    # Berechne die Differenz
    delta = end_time - start_time
    
    # Extrahiere Tage, Stunden, Minuten und Sekunden
    days, seconds = divmod (delta, 3600*24)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    
    # Baue die menschlich lesbare Form auf
    result = []
    if days > 0:
        result.append(f"{int(days)} Tage")
    if hours > 0:
        result.append(f"{int(hours)} Stunden")
    if minutes > 0:
        result.append(f"{int(minutes)} Minuten")
    if seconds > 0:
        result.append(f"{round(seconds,1)} Sekunden")
    
    return ', '.join(result)

def getSearchCount(site, name):
    results = list(site.search("\""+name+"\"", total=500, namespaces=[0]))
    #print(f"Treffer für '{name}' im Artikelnamensraum: {len(results)}")
    return len(results)

def get_cas_numbers(item):

    return [
        claim.getTarget()
        for claim in item.claims.get("P231", [])
    ]

def get_infos_for_substances_test(site, substances):
    """
    Testversion von get_infos_for_substances.
    Erzeugt Zufallswerte statt echte Wikipedia/Wikidata-Abfragen.
    """

    results = defaultdict(lambda: {
        "substances": [],
        "links": [],
        "template_links": [],
        "searchcount": [],
        "has_german": False,
        "german_name": "",
        "langs": -1,
        "cas_nr": "",
        "cas_nrs": [],
        "qids": []
    })

    print("Generate random test data ...")

    for count, (name, wikidata_id, cas_nr) in enumerate(substances, start=1):

        # Zufallswerte erzeugen
        incoming_links = random.randint(0, 50)
        template_links = random.randint(0, incoming_links) if incoming_links > 0 else 0
        searchcount = random.randint(0, 200)
        if random.random() < 0.2:
            has_german = True
        else:
            has_german = False
        langs = random.randint(0, 40)

        # Zufällige CAS-Liste
        cas_nrs = []
        if random.random() < 0.6 and cas_nr != unknown_cas:
            cas_nrs.append(cas_nr)

        # zusätzliche zufällige CAS
        if random.random() < 0.3:
            cas_nrs.append(f"{random.randint(10,9999999)}-{random.randint(10,99)}-{random.randint(0,9)}")

        # zufällige Wikidata Items mit gleicher CAS
        qids = []
        for _ in range(random.randint(0,2)):
            qids.append(f"Q{random.randint(10000,9999999)}")

        key = wikidata_id if wikidata_id != unknown_wikidata else name

        results[key]["substances"].append(name)
        results[key]["links"].append(incoming_links)
        results[key]["template_links"].append(template_links)
        results[key]["searchcount"].append(searchcount)
        results[key]["has_german"] = has_german
        results[key]["german_name"] = name if has_german else ""
        results[key]["langs"] = max(results[key]["langs"], langs)
        results[key]["cas_nr"] = cas_nr
        results[key]["cas_nrs"] = cas_nrs
        results[key]["qids"] = qids
        results[key]["suspicious_instances"].append("Test")

        print(
            f"{count}/{len(substances)} {name}: "
            f"{incoming_links} Links, {template_links} Vorlagen, "
            f"{searchcount} Suche, DE:{has_german}, "
            f"langs:{langs}, cas:{cas_nr}, cas_nrs:{cas_nrs}, qids:{qids}"
        )

        #if (count >= 50):
        #  break

    return results

def get_suspicious_instance_of_item(item):
    """
    Prüft die P31-Einträge eines Wikidata-Items.
    Gibt einen Text zurück, wenn keiner der P31-Werte in der Whitelist ist.
    """
    whitelist = ["Q917125", "Q159226","Q119896085", "Q718074", "Q12140", "Q1069267", "Q1200715","Q8047", 
    "Q67015883","Q1259977","Q1075", "Q169336", "Q55640599", "Q15711994","Q84467700", 
    "Q59199015","Q56256173","Q56256178","Q60280","Q37756", "Q2030064", "Q161179","Q81163", 
    "Q409766","Q134219", "Q8054", "Q898273", "Q417841","Q81505329","Q7251477","Q208467", 
    "Q924146", "Q12370", "Q2286901","Q12870","Q17339814","Q47154513", "Q6714735", "Q2585617", 
    "Q43460564","Q11173", "Q79529", "Q22683747","Q113145171","Q119892838","Q78155096", "Q170409", 
    "Q55662456", "Q67101749", "Q741844", "Q10400865","Q2468248","Q3965272", "Q2330866","Q78782478", 
    "Q67101072",
    "Q141501897",  # type of chemical group
    "Q141501962",  # class of chemical groups
    "Q74892521",   # imprecise class of chemical entities
    "Q422248",     # monoclonal antibody
    "Q447725",     # aluminium alloy
    "Q907347",     # ferroalloy
    "Q609809",     # protein isoform
    "Q68461428",   # transmembrane transport protein superfamily
    "Q911922",     # colourant
    "Q1936581",    # mineral group
    "Q1962961",    # analytical reagent (Nachweisreagenz)
    ]
    
    if not item:
        return ""

    if "P31" not in item.claims:
        return f", für ({item.id}) ist kein Typ im Wikidata Element angegeben"

    found_instances = []

    for claim in item.claims["P31"]:

        target = claim.getTarget()

        try:
            if target.isRedirectPage():
                target = target.getRedirectTarget()
        except Exception as e:
            print(f"Fehler bei {item.id}: {e}")
            return ""

        if target.id in whitelist:
            return ""   # alles ok → keine Ausgabe

        target.get()
        target_label = target.labels.get("de") or target.labels.get("en") or target.id
        found_instances.append(target_label)


    # Wenn wir hier sind: kein P31 in der Whitelist
    label = item.labels.get("de") or item.labels.get("en") or item.id

    return f", Wikidata Element {label} ({item.id}) hat einen verdächtigen Typ: \"{', '.join(found_instances)}\" (nicht in Whitelist)"

def get_infos_for_substances(site, substances):
    results = defaultdict(lambda: {"substances": [], "links": [], "template_links": [], "searchcount": [], "has_german": False, "german_name": "", "langs": -1, "cas_nr" : "", "suspicious_instances": [], "fetch_failed": False})
    repo = site.data_repository()  # Daten-Repository für Wikidata
    
    count = 0
    print("Get information for pages ...")
    for count, (name, wikidata_id, cas_nr) in enumerate(substances, start=1):
        
        qids = get_qids_by_cas(repo, cas_nr)

        searchcount = getSearchCount(site, name)
        
        if wikidata_id == unknown_wikidata:
            incoming_links = count_incoming_links(site, name)
            if (incoming_links > 3):
                incoming_links_templates = count_links_via_templates(site, name)["template"]
            else:
                incoming_links_templates = 0
                
            print(f"{count}/{len(substances)} {name}: {incoming_links} Links, davon Vorlagen {incoming_links_templates}, Suchtreffer: {searchcount}, Deutscher Artikel: {False}, Sprachen: {-1}, cas: {cas_nr}, qids: {qids}")
            
            results[name]["substances"].append(name)
            results[name]["links"].append(incoming_links)
            results[name]["template_links"].append(incoming_links_templates)
            results[name]["has_german"] |= False
            results[name]["german_name"] = ""
            results[name]["langs"] = -1
            results[name]["cas_nr"] = cas_nr
            results[name]["cas_nrs"] = []
            results[name]["qids"] = qids
            results[name]["searchcount"].append(searchcount)
            results[name]["fetch_failed"] = False
        
        else:
            incoming_links = count_incoming_links(site, name)
            if (incoming_links > 3):
                incoming_links_templates = count_links_via_templates(site, name)["template"]
            else:
                incoming_links_templates = 0
            item = getWikidataItem(repo, wikidata_id)
            cas_numbers = []
            fetch_failed = False
            if item:
                wikidata_id = item.id # use redirect id, if it is a redirect
                cas_numbers = get_cas_numbers(item)
            else:
                fetch_failed = True
                        
            result = has_german_wikipedia_link(site, item)
            language_count = count_wikipedia_languages(site, item) if item else 0
            
            suspicious_instance_text = get_suspicious_instance_of_item(item)
            
            print(f"{count}/{len(substances)} {name}: {incoming_links} Links, aus Vorlagen {incoming_links_templates}, Suchtreffer: {searchcount}, Deutscher Artikel: {result["has_german_wikipedia_link"]}, Sprachen: {language_count}, cas: {cas_nr}, cas_nrs: {cas_numbers} ({cas_nr not in cas_numbers}), qids: {qids}{suspicious_instance_text}")
            
            results[wikidata_id]["substances"].append(name)
            results[wikidata_id]["links"].append(incoming_links)
            results[wikidata_id]["template_links"].append(incoming_links_templates)
            results[wikidata_id]["has_german"] |= result["has_german_wikipedia_link"]
            results[wikidata_id]["german_name"] = result["german_page_name"]
            results[wikidata_id]["langs"] = max(results[wikidata_id]["langs"], language_count)
            results[wikidata_id]["cas_nr"] = cas_nr
            results[wikidata_id]["cas_nrs"] = cas_numbers
            results[wikidata_id]["qids"] = qids
            results[wikidata_id]["searchcount"].append(searchcount)
            results[wikidata_id]["fetch_failed"] = fetch_failed
            if (
                suspicious_instance_text
                and suspicious_instance_text not in results[wikidata_id]["suspicious_instances"]
            ):
                results[wikidata_id]["suspicious_instances"].append(suspicious_instance_text)
        
        # if (count >= 100):
        #    break
    return results

def main():
    zeitanfang = time.time()	
    print("Start ...")
    site = pywikibot.Site('de', 'wikipedia')
    
    page_title = "Wikipedia:Redaktion Chemie/Fehlende Substanzen"
    
    print("Get missing substances ...")
    substances = get_missing_substances(site, page_title)
    
    results = get_infos_for_substances(site, substances)
    #results = get_infos_for_substances_test(site, substances)
    
    print("Sorting results ...")
    sorted_results = dict(sorted(results.items(), key=lambda x: (
        not x[1]["has_german"], 
        x[1]["langs"] != -1, 
        -(sum(x[1]["links"]) - sum(x[1]["template_links"])), 
        -x[1]["langs"], 
        -sum(x[1]["searchcount"]), 
        x[1]["substances"][0].lower() if x[1]["substances"] else ""
    )))

    print("Update page ...")
    update_wikipedia_page(site, sorted_results)

    print("\nLaufzeit: ",human_readable_time_difference(zeitanfang, time.time()))

if __name__ == "__main__":
    main()
