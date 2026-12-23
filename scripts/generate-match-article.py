#!/usr/bin/env python3
"""Article automatique après chaque match des SM1.

Dès que la feuille de match d'un match terminé est disponible sur ffhandball.fr, le script :
  - lit la page publique du match (buteurs de chaque équipe) et la feuille de match PDF (déroulé minute par minute) ;
  - écrit la page  évènements/actu-match-AAAA-MM-JJ-adversaire.html  ;
  - mémorise l'article dans data/sm1/articles.json et met à jour la carte « dernier match » de l'accueil.

Tout le texte est construit à partir des chiffres de la feuille (aucun fait inventé). Les numéros de licence et les
mentions médicales de la feuille ne sont jamais lus ni publiés.

Variables d'environnement facultatives :
  FORCE=<id de rencontre>  générer cet article même s'il est ancien ou déjà fait
  MAX_AGE_DAYS=8           ne traiter que les matchs terminés depuis moins de N jours
  DRY=1                    afficher ce qui serait fait, sans rien écrire
"""
import datetime as dt
import html
import io
import json
import os
import random
import re
import sys
import unicodedata
import urllib.request
from pathlib import Path

try:
    import pypdf
except ImportError:  # sans pypdf, l'article se fait quand même avec les seuls buteurs
    pypdf = None

ROOT = Path(__file__).resolve().parent.parent
SRC_ID = 'sm1'
OUT_DIR = ROOT / 'évènements'
STATE = ROOT / 'data' / SRC_ID / 'articles.json'
MAX_AGE = int(os.environ.get('MAX_AGE_DAYS', '8'))
FORCE = os.environ.get('FORCE', '').strip()
DRY = os.environ.get('DRY') == '1'
UA = {'User-Agent': 'Mozilla/5.0 (compatible; hbcr-site-bot)'}

DAYS = ['lundi', 'mardi', 'mercredi', 'jeudi', 'vendredi', 'samedi', 'dimanche']
MONTHS = ['janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet', 'août', 'septembre', 'octobre', 'novembre', 'décembre']
VENUES = {'JEAN GUIMIER': 'gymnase Jean Guimier', 'ALICE MILLIAT': 'gymnase Alice Milliat'}


# ---------------------------------------------------------------- petits outils
def get(url, binary=False):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=40) as r:
        data = r.read()
    return data if binary else data.decode('utf-8', 'replace')


def norm(s):
    s = unicodedata.normalize('NFD', s or '')
    s = ''.join(c for c in s if unicodedata.category(c) != 'Mn')
    return re.sub(r'[\s\-]+', ' ', s).strip().lower()


def esc(s):
    return html.escape(str(s), quote=False)


def ordinal(n, fem=False):
    return ('1re' if fem else '1er') if n == 1 else f'{n}e'


def plural(n, word):
    return f'{n} {word}{"s" if n > 1 else ""}'


def minute(sec):
    return f'{int(sec // 60) + 1}e minute'


def clean_opp(name):
    """« Handball Club de Gagny 1B » -> « Handball Club de Gagny » (sans le numéro d'équipe)."""
    return re.sub(r'\s+\d[A-Z]$', '', name).strip()


def short_opp(name):
    """« Athletic Club de Bobigny » -> « Bobigny » (pour les titres)."""
    stop = {'handball', 'club', 'association', 'sportive', 'athletic', 'de', 'du', 'des', 'la', 'le', 'les',
            'stade', 'olympique', 'as', 'hb', 'hbc', 'ac', 'sports', 'sport'}
    words = [w for w in clean_opp(name).split() if norm(w) not in stop]
    return ' '.join(words) or clean_opp(name)


def person(prenom, nom):
    first = prenom.split('-')[0].strip().title() if prenom else ''
    return f'{first} {nom.title()}'.strip()


def fr_date(iso, with_day=True):
    d = dt.datetime.fromisoformat(iso)
    s = f'{d.day}{"er" if d.day == 1 else ""} {MONTHS[d.month - 1]} {d.year}'
    return f'{DAYS[d.weekday()]} {s}' if with_day else s


# ---------------------------------------------------------------- lecture de la page du match
def read_match_page(url):
    """Renvoie (équipes, joueurs, url_pdf) lus sur la page publique du match, ou None si la feuille n'est pas prête."""
    t = html.unescape(get(url))
    i = t.find("name='competitions---rencontre-liste-joueurs'")
    if i < 0:
        return None
    a = t.index('attributes="', i) + len('attributes="')
    data, _ = json.JSONDecoder().raw_decode(t[a:])
    stats = data.get('statsJoueurs') or []
    if not stats:
        return None
    m = re.search(r'"url":"(https:[^"]*fdm\.fdme[^"]+\.pdf)"', t)
    pdf = m.group(1).replace('\\/', '/') if m else None
    return {'equipe1': data['equipe1'], 'equipe2': data['equipe2']}, stats, pdf


# ---------------------------------------------------------------- lecture de la feuille PDF
EVENT = re.compile(r'(\d{1,3}):(\d{2})\s+(\d+)\s*-\s*(\d+)')


def read_sheet(pdf_url):
    """Feuille PDF -> (salle, événements). Un événement : dict(t, home, away, kind, name)."""
    if not pypdf or not pdf_url:
        return None, []
    reader = pypdf.PdfReader(io.BytesIO(get(pdf_url, binary=True)))
    text = '\n'.join(p.extract_text() or '' for p in reader.pages)
    salle = None
    m = re.search(r'Salle\s+(.+)', text)
    if m:
        salle = m.group(1).strip()
    k = text.find('Déroulé du match')
    if k < 0:
        k = text.lower().find('roul')
    if k < 0:
        return salle, []
    lines = []
    for ln in text[k:].split('\n'):
        n = norm(ln)
        if (n.startswith(('organisateur', 'competition', 'groupe', 'poule', 'deroule du match'))
                or (' / ' in ln and re.search(r'\d+\s+\d+\s*$', ln))):
            continue
        lines.append(ln)
    body = '\n'.join(lines)
    toks = list(EVENT.finditer(body))
    events = []
    for n, tk in enumerate(toks):
        end = toks[n + 1].start() if n + 1 < len(toks) else len(body)
        raw = re.sub(r'\s+', ' ', body[tk.end():end]).strip()
        kind, name = classify(raw)
        events.append({'t': int(tk.group(1)) * 60 + int(tk.group(2)), 'home': int(tk.group(3)),
                       'away': int(tk.group(4)), 'kind': kind, 'name': name})
    return salle, events


def classify(raw):
    n = norm(raw)
    for key, kind in (('but 7m', 'but7'), ('but', 'but'), ('2mn', 'deux'), ('tir', 'tir'), ('arret', 'arret')):
        if n.startswith(key + ' ') or n == key:
            return kind, raw[len(key):].strip()
    return 'autre', ''   # temps morts, cartons, mentions médicales… : ignorés


# ---------------------------------------------------------------- analyse du match
def analyse(events, side_us, roster):
    """Chiffres du déroulé, du point de vue de Romainville (us) contre l'adversaire (them)."""
    if not events:
        return None
    side_them = 'away' if side_us == 'home' else 'home'
    seq = [(0, 0, 0)]
    for e in events:
        seq.append((e['t'], e[side_us], e[side_them]))
    seq.sort(key=lambda x: (x[0], x[1] + x[2]))

    def at(limit):
        cur = (0, 0)
        for t, u, v in seq:
            if t <= limit:
                cur = (u, v)
        return cur

    half = at(1800)
    r10 = at(3000)
    final = (seq[-1][1], seq[-1][2])
    diffs = [(t, u - v, u, v) for t, u, v in seq]
    best_us = max(diffs, key=lambda d: d[1])
    best_them = min(diffs, key=lambda d: d[1])
    # changements de leader
    leader, changes = 0, 0
    for _, d, _, _ in diffs:
        s = (d > 0) - (d < 0)
        if s and leader and s != leader:
            changes += 1
        if s:
            leader = s
    # séries sans réponse
    goals = [e for e in events if e['kind'] in ('but', 'but7')]
    runs, prev, cur = [], None, None
    last_u = last_v = 0
    for e in goals:
        u, v = e[side_us], e[side_them]
        who = 'us' if u > last_u else 'them' if v > last_v else None
        last_u, last_v = u, v
        if who is None:
            continue
        if who == prev:
            cur['n'] += 1
            cur['end'] = e['t']
        else:
            cur = {'who': who, 'n': 1, 'start': e['t'], 'end': e['t']}
            runs.append(cur)
        prev = who
    run_us = max((r for r in runs if r['who'] == 'us'), key=lambda r: r['n'], default=None)
    run_them = max((r for r in runs if r['who'] == 'them'), key=lambda r: r['n'], default=None)
    # joueurs
    def team_of(name):
        return roster.get(norm(name))
    saves = {}
    for e in events:
        if e['kind'] == 'arret' and team_of(e['name']) == 'us':
            saves[e['name']] = saves.get(e['name'], 0) + 1
    susp = {'us': 0, 'them': 0}
    for e in events:
        if e['kind'] == 'deux':
            tm = team_of(e['name'])
            if tm:
                susp[tm] += 1
    seven = sum(1 for e in events if e['kind'] == 'but7' and team_of(e['name']) == 'us')
    first = next((e for e in goals), None)
    # score toutes les dix minutes, gardiens et buteurs des deux côtés, but qui fait basculer le match
    marks = [(mn, at(mn * 60)) for mn in (10, 20, 30, 40, 50)]
    saves_them, after_half = {}, {}
    for e in events:
        if e['kind'] == 'arret' and team_of(e['name']) == 'them':
            saves_them[e['name']] = saves_them.get(e['name'], 0) + 1
        if e['kind'] in ('but', 'but7') and e['t'] > 1800 and team_of(e['name']) == 'us':
            after_half[norm(e['name'])] = after_half.get(norm(e['name']), 0) + 1
    decisive = None
    sign = (final[0] > final[1]) - (final[0] < final[1])
    if sign:
        for e in goals:
            d = (e[side_us] - e[side_them]) * sign
            if d > 0 and decisive is None:
                decisive = e
            elif d <= 0:
                decisive = None
    decisive = decisive and {'t': decisive['t'], 'name': decisive['name'], 'us': decisive[side_us], 'them': decisive[side_them]}
    return {'marks': marks, 'saves_them': saves_them, 'after_half': after_half, 'decisive': decisive, 'half': half, 'r10': r10, 'final': final, 'best_us': best_us, 'best_them': best_them, 'changes': changes,
            'run_us': run_us, 'run_them': run_them, 'saves': saves, 'susp': susp, 'seven': seven,
            'first_goal': (team_of(first['name']), first['name']) if first else None,
            'led_half': half[0] > half[1], 'trailed_half': half[0] < half[1]}


# ---------------------------------------------------------------- rédaction
def lead_words(u, v, opp):
    if u == v:
        return f'les deux équipes sont à égalité, {u} partout'
    if u > v:
        return f"Romainville mène de {plural(u - v, 'but')}, {u} à {v}"
    return f"{opp} mène de {plural(v - u, 'but')}, {v} à {u}"


def segment(before, after, start, end, opp):
    """Une tranche de dix minutes, à partir des scores (Romainville, adversaire) au début et à la fin."""
    du, dv = after[0] - before[0], after[1] - before[1]
    when = f'Entre la {start}e et la {end}e minute' if start else f'Dans les {end} premières minutes'
    if du - dv >= 3:
        what = f'Romainville prend le dessus avec {plural(du, "but")} contre {dv}'
    elif dv - du >= 3:
        what = f'{opp} prend le dessus avec {plural(dv, "but")} contre {du}'
    elif du > dv:
        what = f'Romainville fait un peu mieux, {du} à {dv}'
    elif dv > du:
        what = f'{opp} fait un peu mieux, {dv} à {du}'
    else:
        what = f'les deux équipes marquent autant, {plural(du, "but")} chacune'
    return f'{when}, {what} : {lead_words(after[0], after[1], opp)}.'


def write_text(ctx):
    us, them = ctx['us'], ctx['them']
    opp, S = ctx['opp'], ctx['short']
    a = ctx.get('an')
    rnd = random.Random(int(ctx['id']))
    margin = abs(us - them)
    win, loss = us > them, us < them
    home = ctx['home']
    j = ctx['journee']

    max_deficit = -a['best_them'][1] if a and a['best_them'][1] < 0 else 0
    max_lead = a['best_us'][1] if a and a['best_us'][1] > 0 else 0
    comeback = bool(a) and win and max_deficit >= 3
    dominant = win and margin >= 8
    close = margin <= 2

    # titre
    if win:
        if comeback:
            title = ('Romainville', f'renverse {S}')
        elif dominant:
            title = ('Une victoire', 'sans appel')
        elif close:
            title = ('Une victoire', 'arrachée')
        else:
            title = rnd.choice([('Romainville', f"s'impose face à {S}"), ('Les Romainvillois', f'battent {S}'),
                                ('Victoire', f'contre {S}')])
        tag, tag_gold = 'Victoire', True
    elif loss:
        if close:
            title = ('Défaite', 'au bout du suspense')
        else:
            title = rnd.choice([('Romainville', f"s'incline face à {S}"), ('Défaite', f'face à {S}')])
        tag, tag_gold = 'Défaite', False
    else:
        title = rnd.choice([('Match nul', f'face à {S}'), ('Le partage', f'des points avec {S}')])
        tag, tag_gold = 'Match nul', False

    # chapô
    verb = "s'imposent" if win else "s'inclinent" if loss else 'font match nul'
    score_txt = f'{us} à {them}'
    if win or loss:
        lead = f'Les Romainvillois {verb} {score_txt} {("face à " + opp) if home else ("chez " + opp)}, lors de la {ordinal(j, True)} journée de championnat.'
    else:
        lead = f'Les Romainvillois font match nul {score_txt} {("face à " + opp) if home else ("chez " + opp)}, lors de la {ordinal(j, True)} journée de championnat.'
    if comeback:
        lead += f' Menés de {plural(max_deficit, "but")}, ils renversent la rencontre.'
    elif a and win and not a['trailed_half'] and max_deficit <= 1 and margin >= 3:
        lead += ' Ils gardent le contrôle du match.'

    p = []   # paragraphes : (titre h3 ou None, texte)
    date_txt = fr_date(ctx['date'])
    hour = dt.datetime.fromisoformat(ctx['date']).strftime('%Hh%M').replace('h00', 'h')
    kickoff = date_txt.split(' ', 1)[0]
    if home:
        meet = f"reçoit {opp}" + (f" au {ctx['venue']}" if ctx['venue'] else '')
    else:
        meet = f"se déplace chez {opp}"
    intro = (f"Pour la {ordinal(j, True)} journée de la {ctx['competition']}, le HBC Romainville {meet}. "
             f"Coup d'envoi {kickoff} à {hour}. ")
    if win:
        intro += f"Au coup de sifflet final, c'est une victoire {score_txt}."
    elif loss:
        intro += f"Au coup de sifflet final, Romainville s'incline {score_txt}."
    else:
        intro += f"Les deux équipes se quittent sur un match nul, {score_txt}."
    p.append((None, intro))

    if a:
        h_us, h_them = a['half']
        first = ''
        if a['first_goal'] and a['first_goal'][0] in ('us', 'them') and ctx.get('names'):
            nm = ctx['names'].get(norm(a['first_goal'][1]))
            if nm:
                first = f" {nm} ouvre le score pour {'Romainville' if a['first_goal'][0] == 'us' else opp}."
        if h_us > h_them:
            h = f"Romainville rentre aux vestiaires avec {plural(h_us - h_them, 'but')} d'avance, {h_us} à {h_them}."
        elif h_us < h_them:
            h = f"Romainville est mené à la pause, {h_us} à {h_them}."
        else:
            h = f"Les deux équipes se séparent à la pause sur un score de parité, {h_us} partout."
        extra = ''
        bu, bt = a['best_us'], a['best_them']
        if bu[1] >= 3 and bu[0] <= 1800:
            extra = f" L'écart maximal de la période est de {plural(bu[1], 'but')} en faveur de Romainville, à la {minute(bu[0])} ({bu[2]}-{bu[3]})."
        elif bt[1] <= -3 and bt[0] <= 1800:
            extra = f" {S} compte jusqu'à {plural(-bt[1], 'but')} d'avance, à la {minute(bt[0])} ({bt[2]}-{bt[3]})."
        sc_at = dict(a['marks'])
        p.append(('Première période', ' '.join(x for x in (
            first.strip(), segment((0, 0), sc_at[10], 0, 10, S), segment(sc_at[10], sc_at[20], 10, 20, S),
            segment(sc_at[20], sc_at[30], 20, 30, S), "C'est le score à la pause.") if x)))

        s2 = [segment(sc_at[30], sc_at[40], 30, 40, S), segment(sc_at[40], sc_at[50], 40, 50, S)]
        if a['changes'] >= 2:
            s2.append(f"Le match change {a['changes']} fois de leader.")
        ru, rt = a['run_us'], a['run_them']
        if ru and ru['n'] >= 4 and ru['n'] >= (rt['n'] if rt else 0):
            s2.append(f"Romainville signe une série de {ru['n']} buts sans réponse, entre la {minute(ru['start'])} et la {minute(ru['end'])}.")
        elif rt and rt['n'] >= 4:
            s2.append(f"{S} répond par une série de {rt['n']} buts d'affilée, entre la {minute(rt['start'])} et la {minute(rt['end'])}.")
        if comeback:
            bt = a['best_them']
            s2.append(f"Mené de {plural(max_deficit, 'but')} à la {minute(bt[0])} ({bt[2]}-{bt[3]}), Romainville revient et reprend l'avantage.")
        r_us, r_them = a['r10']
        f_us, f_them = a['final']
        lu, lv = f_us - r_us, f_them - r_them
        if lu > lv:
            s2.append(f'Romainville remporte les dix dernières minutes, {lu} à {lv}.')
        elif lv > lu:
            s2.append(f'{S} remporte les dix dernières minutes, {lv} à {lu}.')
        else:
            s2.append(f'Les dix dernières minutes se jouent à égalité, {plural(lu, "but")} de chaque côté.')
        if close and abs(f_us - f_them) <= 2:
            s2.append('Il faut attendre les dernières secondes pour être fixé.' if abs(r_us - r_them) <= 1 else '')
        p.append(('Deuxième période', ' '.join(x for x in s2 if x)))
        d = a['decisive']
        if d:
            nm = ctx['names'].get(norm(d['name']))
            side = 'Romainville' if win else S
            if nm:
                p.append(('Le tournant', f"À la {minute(d['t'])}, {nm} marque le but qui donne l'avantage à {side} pour de bon "
                          f"({d['us']}-{d['them']}). {side} ne sera plus rejoint jusqu'au coup de sifflet final."))

    # buteurs
    b = []
    top = ctx['scorers']
    if top:
        best = top[0]
        txt_best = f"{best[0]} est le meilleur marqueur de Romainville avec {plural(best[1], 'but')}"
        if a:
            second = next((a['after_half'].get(k, 0) for k, v in ctx['names'].items() if v == best[0]), 0)
            if second:
                txt_best += f', dont {second} après la pause'
        b.append(txt_best + '.')
        if len(top) > 1:
            rest = [f'{n} ({g})' for n, g in top[1:]]
            joined = rest[0] if len(rest) == 1 else ', '.join(rest[:-1]) + ' et ' + rest[-1]
            b.append(f'Ont aussi marqué : {joined}.')
        b.append(f"Au total, {plural(len(top), 'joueur')} de Romainville trouvent le chemin des filets.")
    others = ctx.get('opp_scorers') or []
    if others:
        names_o = [f"{n} ({g})" for n, g in others[:3]]
        joined_o = names_o[0] if len(names_o) == 1 else ', '.join(names_o[:-1]) + ' et ' + names_o[-1]
        b.append(f"Côté {S}, les meilleurs buteurs sont {joined_o}.")
    if b:
        p.append(('Les buteurs', ' '.join(b)))

    # gardiens et discipline
    c = []
    if a:
        def keepers(saves):
            out = [f"{ctx['names'].get(norm(k), k.title())} ({plural(v, 'arrêt')})"
                   for k, v in sorted(saves.items(), key=lambda kv: -kv[1])]
            return out[0] if len(out) == 1 else ', '.join(out[:-1]) + ' et ' + out[-1]
        if a['saves']:
            c.append(f"Dans les buts de Romainville : {keepers(a['saves'])}.")
        if a['saves_them']:
            c.append(f"En face : {keepers(a['saves_them'])}.")
        if a['seven']:
            c.append(f"Romainville transforme {plural(a['seven'], 'jet')} de 7 mètres.")
        su = a['susp']
        if su['us'] or su['them']:
            c.append(f"Côté sanctions, {plural(su['us'], 'exclusion')} de 2 minutes pour Romainville contre {su['them']} pour {S}.")
    if c:
        p.append(('Gardiens et discipline', ' '.join(c)))

    # la saison
    se = ctx.get('season')
    if se and se['played'] > 1:
        t = (f"Sur ses {se['played']} premiers matchs de championnat, Romainville a marqué {se['avg_for']} buts "
             f"et en a encaissé {se['avg_against']} en moyenne.")
        if se['streak'] >= 2:
            t += f" L'équipe reste sur {se['streak']} victoires de suite."
        p.append(('La saison', t))

    # suite
    tail = []
    st = ctx.get('standing')
    if not st and ctx.get('old_standing'):
        tail.append(ctx['old_standing'])
    if st:
        tail.append(f"À l'issue de la {ordinal(j, True)} journée, Romainville occupe la {ordinal(st['rank'], True)} place du classement avec {plural(st['points'], 'point')}"
                    f" ({st['won']} victoires, {st['drawn']} nuls, {st['lost']} défaites).")
    nx = ctx.get('next')
    if ctx.get('old_next'):
        tail.append(ctx['old_next'])
    elif nx:
        d = dt.datetime.fromisoformat(nx['date'])
        h2 = d.strftime('%Hh%M').replace('h00', 'h')
        who = nx['away'] if nx['home'] == 'Romainville' else nx['home']
        lieu = f"à domicile contre {clean_opp(who)}" if nx['home'] == 'Romainville' else f"chez {clean_opp(who)}"
        tail.append(f"Prochain rendez-vous : {DAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]} à {h2}, {lieu}.")
    if tail:
        p.append(('Et maintenant ?', ' '.join(tail)))

    closing = {True: 'Bravo aux joueurs et merci aux supporters présents !', False: 'Place à la suite : rendez-vous au prochain match.'}[win] if (win or loss) else 'Un point précieux : rendez-vous au prochain match.'
    return {'title': title, 'tag': tag, 'tag_gold': tag_gold, 'lead': lead, 'paras': p, 'closing': closing,
            'plain_title': f'{title[0]} {title[1]}'}


# ---------------------------------------------------------------- pages HTML
def article_html(ctx, txt, head, foot, fname):
    def h3(t):
        return f'<h3>{esc(t)}</h3>\n          ' if t else ''
    body = '\n\n          '.join(f'{h3(t)}<p>{esc(x)}</p>' for t, x in txt['paras'])
    home_n, away_n = (ctx['us'], ctx['them']) if ctx['home'] else (ctx['them'], ctx['us'])
    win_cls = lambda n, m: ' class="win"' if n > m else ''
    us_block = '<div class="scoreboard__team is-us"><img src="../assets/logo.png" alt="HBC Romainville"><span>Romainville</span><small>' + ('Domicile' if ctx['home'] else 'Extérieur') + '</small></div>'
    opp_block = f'<div class="scoreboard__team"><img src="../{esc(ctx["opp_logo"])}" alt="{esc(ctx["opp"])}"><span>{esc(ctx["short"])}</span><small>{"Extérieur" if ctx["home"] else "Domicile"}</small></div>'
    left, right = (us_block, opp_block) if ctx['home'] else (opp_block, us_block)
    steps = ''
    a = ctx.get('an')
    if a:
        for mn, (hu, hv) in a['marks']:
            hl, hr = (hu, hv) if ctx['home'] else (hv, hu)
            label = 'Mi-temps' if mn == 30 else f'{mn}e minute'
            steps += f'<li><b>{label}</b><span>{hl} – {hr}</span></li>' + chr(10) + ' ' * 14
    steps += f'<li><b>Score final</b><span>{home_n} – {away_n}</span></li>'
    hero_h1 = f'{esc(txt["title"][0])} <span>{esc(txt["title"][1])}</span>'
    desc = txt['lead'][:155].rstrip()
    page = head
    page = re.sub(r'<title>.*?</title>', lambda m: f'<title>{esc(txt["plain_title"])} – HBC Romainville</title>', page, flags=re.S)
    page = re.sub(r'(<meta name="description" content=")[^"]*"', lambda m: m.group(1) + html.escape(desc) + '"', page)
    main = f'''<main>
    <section class="page-hero page-hero--small">
      <div class="hero__bg"></div>
      <div class="container page-hero__inner">
        <p class="eyebrow">Actualité · Seniors masculins · Journée {ctx['journee']}</p>
        <h1>{hero_h1}</h1>
        <p class="page-hero__lead">{esc(txt['lead'])}</p>
      </div>
    </section>

    <section class="article">
      <div class="container article__inner article__inner--result">
        <aside class="article__side">
          <div class="scoreboard">
            <p class="scoreboard__comp">{esc(ctx['competition'])} · Journée {ctx['journee']}</p>
            <div class="scoreboard__row">
              {left}
              <div class="scoreboard__score"><span{win_cls(away_n, home_n)}>{home_n}</span><i>–</i><span{win_cls(home_n, away_n)}>{away_n}</span></div>
              {right}
            </div>
            <ul class="scoreboard__steps">
              {steps}
            </ul>
          </div>
        </aside>

        <div class="article__text">
          <p class="article__date">{esc(fr_date(ctx['date']).capitalize())}{(' · ' + esc(ctx['venue_full'])) if ctx.get('venue_full') else ''}</p>
          <h2>{esc(ctx['h2'])}</h2>
          {body}

          <p class="article__welcome">{esc(txt['closing'])}</p>

          <div class="hero__cta">
            <a class="btn btn--gold" href="{esc(ctx['match_url'])}" target="_blank" rel="noopener">Voir le match sur FFHandball</a>
            <a class="btn btn--ghost" href="../index.html#actus">Retour aux actualités</a>
          </div>
        </div>
      </div>
    </section>
  </main>

  '''
    return page + main + foot


def card_html(e):
    tag_cls = 'tag tag--gold' if e['tag_gold'] else 'tag'
    return f'''<a class="card card--featured card--poster card--result" href="évènements/{e['file']}">
            <div class="card__poster card__result">
              <span class="{tag_cls}">{esc(e['tag'])}</span>
              <div class="card__result-logos"><img src="assets/logo.png" alt="HBC Romainville"><img src="{esc(e['opp_logo'])}" alt="{esc(e['opp'])}"></div>
              <strong>{e['us']} – {e['them']}</strong>
              <small>SM1 · Journée {e['journee']}</small>
            </div>
            <div class="card__body">
              <time>{esc(fr_date(e['date']).capitalize())}</time>
              <h3>{esc(e['title'])}</h3>
              <p>{esc(e['lead'])}</p>
              <span class="card__more">Lire le récit →</span>
            </div>
          </a>'''


def update_home(state):
    idx = ROOT / 'index.html'
    with open(idx, encoding='utf-8', newline='') as f:
        s = f.read()
    a, b = '<!-- AUTO-MATCH-START -->', '<!-- AUTO-MATCH-END -->'
    if a not in s or b not in s:
        print('  ! repères AUTO-MATCH absents de index.html : carte non mise à jour')
        return
    nl = '\r\n' if '\r\n' in s else '\n'
    arts = sorted(state['articles'].values(), key=lambda e: e['date'])
    if arts:
        block = nl.join([a, '          ' + card_html(arts[-1]).replace('\n', nl), '          ' + b])
    else:
        block = a + b
    new = re.sub(re.escape(a) + r'.*?' + re.escape(b), lambda m: block, s, flags=re.S)
    if new != s:
        with open(idx, 'w', encoding='utf-8', newline='') as f:
            f.write(new)


def update_actus_page(state):
    """Page « Toutes les actualités » : tous les articles de match, du plus récent au plus ancien."""
    page = ROOT / 'actualites.html'
    if not page.exists():
        return
    with open(page, encoding='utf-8', newline='') as f:
        s = f.read()
    a, b = '<!-- AUTO-MATCH-LIST-START -->', '<!-- AUTO-MATCH-LIST-END -->'
    if a not in s or b not in s:
        print('  ! repères AUTO-MATCH-LIST absents de actualites.html')
        return
    nl = '\r\n' if '\r\n' in s else '\n'
    arts = sorted(state['articles'].values(), key=lambda e: e['date'], reverse=True)
    inner = [a] + ['          ' + card_html(e).replace('\n', nl) for e in arts] + ['          ' + b]
    block = nl.join(inner)
    new = re.sub(re.escape(a) + r'.*?' + re.escape(b), lambda m: block, s, flags=re.S)
    if new != s:
        with open(page, 'w', encoding='utf-8', newline='') as f:
            f.write(new)


# ---------------------------------------------------------------- programme principal
def main():
    sources = json.loads((ROOT / 'scripts' / 'sources.json').read_text(encoding='utf-8'))
    src = next(x for x in sources if x['id'] == SRC_ID)
    base = src['url'].rstrip('/') + '/'
    mdata = json.loads((ROOT / 'data' / SRC_ID / 'matches.json').read_text(encoding='utf-8'))
    matches = mdata['matches']
    state = json.loads(STATE.read_text(encoding='utf-8')) if STATE.exists() else {'articles': {}}
    now = dt.datetime.now()

    todo = []
    for m in matches:
        if not m.get('score'):
            continue
        if FORCE:
            if m['id'] == FORCE:
                todo.append(m)
            continue
        age = (now - dt.datetime.fromisoformat(m['date'])).days
        if m['id'] not in state['articles'] and 0 <= age <= MAX_AGE:
            todo.append(m)
    if not todo:
        print('Article : aucun match à traiter.')
        return

    tpl = (OUT_DIR / 'actu-coupe93.html').read_text(encoding='utf-8')
    head, foot = tpl[:tpl.index('<main>')], tpl[tpl.index('</main>') + len('</main>'):]
    head = head.replace('\r\n', '\n')
    foot = foot.replace('\r\n', '\n')
    done_any = False

    for m in todo:
        url = base + f"rencontre-{m['id']}/"
        print(f"Article : {m['home']} {m['score'][0]}-{m['score'][1]} {m['away']} ({url})")
        try:
            page = read_match_page(url)
        except Exception as ex:  # réseau, page changée…
            print('  ! page illisible :', ex)
            continue
        if not page:
            print('  → feuille de match pas encore disponible, on réessaiera.')
            continue
        teams, stats, pdf = page
        us_is_home = 'romainvill' in norm(teams['equipe1']['libelle'])
        us_team, them_team = (teams['equipe1'], teams['equipe2']) if us_is_home else (teams['equipe2'], teams['equipe1'])
        sc = m['score']
        us_goal = sum(int(p['buts'] or 0) for p in stats if p['equipeId'] == us_team['id'])
        them_goal = sum(int(p['buts'] or 0) for p in stats if p['equipeId'] == them_team['id'])
        us_sc, them_sc = (sc[0], sc[1]) if us_is_home else (sc[1], sc[0])
        if (us_goal, them_goal) != (us_sc, them_sc):
            print(f'  → buteurs incomplets ({us_goal}-{them_goal} pour {us_sc}-{them_sc}), on réessaiera.')
            continue

        roster, names = {}, {}
        for p in stats:
            key = norm(f"{p['nom']} {p['prenom']}")
            roster[key] = 'us' if p['equipeId'] == us_team['id'] else 'them'
            names[key] = person(p['prenom'], p['nom'])
        mine = sorted(((names[norm(f"{p['nom']} {p['prenom']}")], int(p['buts'] or 0), int(p['numero'] or 0))
                       for p in stats if p['equipeId'] == us_team['id'] and int(p['buts'] or 0) > 0), key=lambda x: (-x[1], x[2]))
        theirs = sorted(((names[norm(f"{p['nom']} {p['prenom']}")], int(p['buts'] or 0))
                         for p in stats if p['equipeId'] == them_team['id'] and int(p['buts'] or 0) > 0), key=lambda x: -x[1])

        salle, events = None, []
        try:
            salle, events = read_sheet(pdf)
        except Exception as ex:
            print('  ! feuille PDF illisible, article sans déroulé :', ex)
        side_us = 'home' if us_is_home else 'away'
        if events and (events[-1]['home'], events[-1]['away']) != (sc[0], sc[1]):
            print('  ! le déroulé ne retombe pas sur le score final : article sans déroulé')
            events = []
        an = analyse(events, side_us, roster) if events else None

        opp_name = m['away'] if m['home'] == 'Romainville' else m['home']
        opp_logo = m['awayLogo'] if m['home'] == 'Romainville' else m['homeLogo']
        venue = None
        if us_is_home and salle:
            venue = next((v for k, v in VENUES.items() if k in salle.upper()), None) or ('salle ' + salle.title())
        ctx = {
            'id': m['id'], 'date': m['date'], 'journee': m['journee'], 'competition': re.sub(r'\s+', ' ', m['competition']),
            'home': us_is_home, 'us': us_sc, 'them': them_sc, 'opp': clean_opp(opp_name), 'short': short_opp(opp_name),
            'opp_logo': opp_logo, 'venue': venue, 'venue_full': (venue[0].upper() + venue[1:]) if venue else '',
            'scorers': [(n, b) for n, b, _ in mine], 'opp_top': theirs[0] if theirs else None, 'an': an, 'names': names,
            'match_url': url,
        }
        st = json.loads((ROOT / 'data' / SRC_ID / 'standings.json').read_text(encoding='utf-8')).get('table', [])
        row = next((r for r in st if norm(r['team']).startswith('romainville')), None)
        if row and row.get('played') == m['journee']:
            ctx['standing'] = row
        nxt = [x for x in matches if x['date'] > m['date'] and not x.get('score')]
        if nxt:
            ctx['next'] = min(nxt, key=lambda x: x['date'])

        ctx['opp_scorers'] = theirs
        played = [x for x in matches if x.get('score') and x['date'] <= m['date']]
        res = [(x['score'][0], x['score'][1]) if x['home'] == 'Romainville' else (x['score'][1], x['score'][0]) for x in played]
        if res:
            streak = 0
            for u, v in reversed(res):
                if u <= v:
                    break
                streak += 1
            ctx['season'] = {'played': len(res), 'won': sum(u > v for u, v in res), 'drawn': sum(u == v for u, v in res),
                             'lost': sum(u < v for u, v in res), 'streak': streak,
                             'avg_for': round(sum(u for u, _ in res) / len(res)), 'avg_against': round(sum(v for _, v in res) / len(res))}
        previous = state['articles'].get(m['id'])
        if previous and (OUT_DIR / previous['file']).exists():
            old_page = html.unescape((OUT_DIR / previous['file']).read_text(encoding='utf-8'))
            found = re.search("(À l'issue de la [^<]*?défaites[)][.])", old_page)
            ctx['old_standing'] = found.group(1) if found else None
            found = re.search('(Prochain rendez-vous : [^<]*?[.])(?= |<)', old_page)
            ctx['old_next'] = found.group(1) if found else None
        txt = write_text(ctx)
        names2 = ('Romainville', ctx['short']) if us_is_home else (ctx['short'], 'Romainville')
        ctx['h2'] = f"{names2[0]} – {names2[1]} : {sc[0]}-{sc[1]}"
        slug = re.sub(r'[^a-z0-9]+', '-', norm(ctx['short'])).strip('-')
        fname = f"actu-match-{m['date'][:10]}-{slug}.html"
        page_html = article_html(ctx, txt, head, foot, fname)
        if DRY:
            print('  [DRY]', fname, '|', txt['plain_title'], '|', txt['lead'])
            continue
        (OUT_DIR / fname).write_text(page_html, encoding='utf-8', newline='\n')
        state['articles'][m['id']] = {
            'id': m['id'], 'date': m['date'], 'file': fname, 'tag': txt['tag'], 'tag_gold': txt['tag_gold'],
            'title': txt['plain_title'], 'lead': txt['lead'], 'us': us_sc, 'them': them_sc, 'journee': m['journee'],
            'opp': ctx['opp'], 'opp_logo': opp_logo,
        }
        done_any = True
        print('  → écrit :', fname)

    if done_any and not DRY:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        update_home(state)
        update_actus_page(state)


if __name__ == '__main__':
    sys.exit(main())
