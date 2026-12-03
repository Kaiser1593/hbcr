#!/usr/bin/env python3
"""Reste-t-il quelque chose à chercher ? (évite des requêtes inutiles à ffhandball.fr)

Utilisé par le robot GitHub pendant les passages fréquents du week-end. Il répond « oui » seulement si :
  1. un match déjà joué (de moins de PENDING_DAYS jours) n'a pas encore de résultat dans les données ; ou
  2. un match SM1 est terminé mais son article n'est pas encore fait (la feuille de match n'est pas encore là).
Dès qu'un match a son résultat (et, pour la SM1, son article), il n'est plus cherché. Quand tout est trouvé,
le robot ne fait plus rien jusqu'au prochain match ; le passage quotidien du matin (mardi à vendredi) et celui du
lundi matin continuent de rafraîchir le calendrier, quoi qu'il arrive.

Écrit « work=true » ou « work=false » dans le fichier GITHUB_OUTPUT (ou à l'écran en local).
Variable facultative : NOW=AAAA-MM-JJTHH:MM (heure de Paris) pour tester une autre date.
"""
import datetime as dt
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PENDING_DAYS = 5      # un match sans résultat depuis plus de 5 jours n'est plus guetté (reporté, forfait…)
MATCH_MINUTES = 100   # durée estimée d'un match, mi-temps comprise, avant de chercher son résultat
ARTICLE_DAYS = 8      # même fenêtre que generate-match-article.py


def paris_now():
    if os.environ.get('NOW'):
        return dt.datetime.fromisoformat(os.environ['NOW'])
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo('Europe/Paris')).replace(tzinfo=None)
    except Exception:
        return dt.datetime.utcnow() + dt.timedelta(hours=1)


def main():
    now = paris_now()
    sources = json.loads((ROOT / 'scripts' / 'sources.json').read_text(encoding='utf-8'))
    reasons = []
    for sid in sorted({s['id'] for s in sources}):
        f = ROOT / 'data' / sid / 'matches.json'
        if not f.exists():
            continue
        done = {}
        if sid == 'sm1':
            sf = ROOT / 'data' / 'sm1' / 'articles.json'
            done = json.loads(sf.read_text(encoding='utf-8')).get('articles', {}) if sf.exists() else {}
        for m in json.loads(f.read_text(encoding='utf-8')).get('matches', []):
            start = dt.datetime.fromisoformat(m['date'])
            over = start + dt.timedelta(minutes=MATCH_MINUTES)
            age_days = (now - start).days
            if over > now:
                continue                                   # pas encore joué (ou pas fini)
            if not m.get('score'):
                if age_days <= PENDING_DAYS and not m.get('tbc'):
                    reasons.append(f"{sid} : résultat manquant ({m['home']} - {m['away']}, {m['date'][:10]})")
            elif sid == 'sm1' and m['id'] not in done and 0 <= age_days <= ARTICLE_DAYS:
                reasons.append(f"sm1 : feuille de match à chercher ({m['home']} - {m['away']}, {m['date'][:10]})")
    work = bool(reasons)
    for r in reasons:
        print('  ·', r)
    print('→ à chercher' if work else '→ rien à chercher : tous les résultats connus et les articles faits')
    line = f'work={"true" if work else "false"}'
    out = os.environ.get('GITHUB_OUTPUT')
    if out:
        with open(out, 'a', encoding='utf-8') as fh:
            fh.write(line + '\n')
    else:
        print(line)


if __name__ == '__main__':
    main()
