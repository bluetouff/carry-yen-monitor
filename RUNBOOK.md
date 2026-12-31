# Déploiement sûr de Carry Yen sur yct.l0g.fr

`yct.l0g.fr` est la référence de production. Le dépôt Git est l'unique source;
un bundle plat local ne doit plus être maintenu à la main. Une release est un
artefact à liste blanche, lié à un SHA Git, accompagné de ses sommes SHA-256 et
sans `.git`, configuration locale ni secret.

```
timer systemd
     |
     v
build_snapshot.py --> CFTC Legacy + CFTC TFF + BCE + FRED
     |                     |
     |                     +-- BoJ: valeur revue contre le calendrier officiel
     |                     +-- Massive optionnel vers market.json
     v
candidate.json --> verify_snapshot.py --> data.json, promotion atomique
     |
     +--> status.json, résultat de chaque tentative

Apache 443 --> application statique + data.json + status.json + market.json optionnel
```

## 1. Contrats à préserver

- URLs: `https://yct.l0g.fr/`, `/en/`, `/data.json`, `/status.json` et `/market.json` si Massive est configuré.
- `/` reste la route française et `/en/` la route anglaise complète. Elles partagent strictement `app.css`, `app.js` et les mêmes JSON canoniques.
- La charte l0g et les liens vers `https://l0g.fr/` sont communs aux deux langues. JetBrains Mono et sa licence résident dans `web/fonts/`, figurent dans le manifeste et sont installées, sauvegardées et restaurées avec le front. `verify_live.py` compare aussi leurs octets en HTTPS.
- Les favicons l0g SVG et ICO sont de même origine, versionnés par leur empreinte dans les deux HTML et couverts par le manifeste, la sauvegarde, le rollback et le vérificateur HTTPS.
- Le navigateur ne contacte que `yct.l0g.fr`: aucun script, pixel, police, image ou appel automatique tiers.
- `data.json` est toujours le dernier snapshot intégralement sain. Une panne ne le modifie jamais.
- `status.json` expose le dernier contrôle, avec codes d'erreur normalisés, sans URL signée ni message brut pouvant contenir un secret.
- CFTC Legacy et TFF utilisent exclusivement le contrat CME JPY `097741`. Les 170 semaines civiles incluent la semaine du dernier relevé. On lit jusqu'à 342 lignes par flux puis on vérifie la fenêtre complète, les dates et les intérêts ouverts communs. Les deux catégories restent distinctes.
- USD/JPY canonique est la référence quotidienne BCE. `market.json` est un spot Massive optionnel, séparé et horodaté.
- Si l'API Data BCE échoue, tarde ou régresse, le collecteur vérifie l'[archive historique BCE](https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip) en mémoire. Les deux canaux doivent fournir la série complète des jours TARGET de la fenêtre demandée. Aucun raccord du dernier point à une ancienne série. `status.json` indique le canal du contrôle (`sources.fx.source_url`), `data.json` garde celui de la série publiée. Un changement de canal seul ne renouvelle pas la publication.
- La BCE publie vers 16 h (heure locale de Francfort/Paris), sans minute garantie. Le fixing officiel du jour est accepté dès sa présence; la veille ouvrée TARGET reste tolérée jusqu'à 17 h seulement. Une date future ou un jour de fermeture TARGET est refusé. La grâce fixe une ancienneté maximale, jamais une date exacte obligatoire. En cas de rejet, `observed_as_of` et `expected_as_of` décrivent la réponse refusée; `data_as_of` peut encore désigner le dernier snapshot conservé.
- La formule de risque `1.0.0` reste explicitement heuristique. Toute nouvelle pondération exige un backtest documenté.
- Les calendriers CFTC et BoJ versionnés dans `config/source-calendars.json` doivent être renouvelés avant `valid_through`.
- La grâce CFTC tolère l'ancien rapport pendant 90 minutes après l'heure officielle de publication, tout en acceptant immédiatement le nouveau. Elle n'autorise aucun rapport avant sa publication prévue.
- Le taux revu, la date, l'URL et l'empreinte SHA-256 du PDF BoJ sont ancrés dans `config/boj-policy.json`. Le builder, le validateur et l'activation lisent ce même contrat. Une nouvelle décision à taux inchangé peut être confirmée depuis l'accueil officiel anglais : un unique bloc `Guideline`, la cible identique au taux revu déjà en vigueur et le lien daté vers le dernier communiqué doivent concorder dans la même réponse HTML et avec l'index annuel. Le PDF est téléchargé et son empreinte conservée, sans prétendre à une revue automatique de son texte. Le mode `official-guideline-confirmed`, la dernière revue `reviewed_policy_as_of` et la preuve `policy_confirmation` restent explicites dans le snapshot. Une variation, une transition non encore effective, une ambiguïté, une URL externe ou une incohérence conserve le blocage. Aucune dépendance PDF ni donnée de remplacement.
- Une décision annoncée peut prendre effet plusieurs jours plus tard. Si l'index titre « Change in the Guideline for Money Market Operations », l'ancienne cible peut encore figurer sur l'accueil : aucun changement de directive n'est confirmé par cette page seule. Le contrat BoJ v2 conserve `previous_rate` et `effective_from`, en plus du taux annoncé `rate` et de la date de décision `data_as_of`. Le builder utilise le taux en vigueur à la date japonaise du contrôle. La bascule produit un nouveau snapshot même si les séries de marché sont inchangées; le validateur refuse l'ancien taux après la date d'effet.
- Collecte horaire à `:15`, étalée sur deux minutes. Un échec du service est rejoué après cinq minutes, avec au plus trois démarrages sur trente minutes; le créneau horaire suivant permet une nouvelle récupération après épuisement de cette limite. Un contrôle sain reste obligatoire avant toute nouvelle publication. En cas d'incident temporaire, l0g peut identifier séparément le dernier score vérifié.
- L'activation valide les deux unités systemd avant modification. Elle arrête aussi le service pour annuler une éventuelle reprise en attente, puis remet à zéro la limite d'échecs pour le nouveau code. Le rollback fait de même avant de restaurer l'ancien ensemble.

- Au changement d'année à Tokyo, seule une 404 sur le nouvel index annuel peut être normale. Avant l'heure prévue de la première décision, l'[annuaire BoJ](https://www.boj.or.jp/en/mopo/mpmdeci/index.htm) et la directive en vigueur doivent encore désigner l'index précédent. Le collecteur vérifie le taux, la dernière décision déjà validée et son PDF, sans redater la décision. Une annonce plus récente, un index illisible ou une discordance bloque la publication. Le nouvel index est retenté à chaque collecte.

## 2. Préflight local

Depuis un checkout propre du commit candidat:

```bash
python3 -m py_compile build_snapshot.py yct_quality.py verify_snapshot.py verify_live.py gen_sample.py tools/release.py tests/test_yct.py
python3 -m unittest discover -s tests -v
node --check web/app.js
bash -n deploy/activate-release.sh
```

Générer un candidat réel hors production:

```bash
mkdir -p /private/tmp/yct-candidate
OUT_PATH=/private/tmp/yct-candidate/data.json \
STATUS_PATH=/private/tmp/yct-candidate/status.json \
CANDIDATE_PATH=/private/tmp/yct-candidate/candidate.json \
MARKET_PATH=/private/tmp/yct-candidate/market.json \
SOURCE_CALENDAR_PATH="$PWD/config/source-calendars.json" \
BOJ_POLICY_PATH="$PWD/config/boj-policy.json" \
python3 build_snapshot.py

python3 verify_snapshot.py /private/tmp/yct-candidate/data.json \
  --status-path /private/tmp/yct-candidate/status.json \
  --calendar-path config/source-calendars.json \
  --boj-policy-path config/boj-policy.json
```

Rejouer une seconde fois le builder et vérifier que le SHA-256 de `data.json`
ne change pas quand les observations sont identiques. Seul `status.json` doit
recevoir un nouveau `checked_at` et `reason=unchanged`.

## 3. Commit, CI et artefact exact

Après commit et push:

```bash
git status --short
git rev-parse HEAD
gh run list --branch main --limit 5
```

Attendre la réussite du workflow du SHA exact. Construire ensuite l'artefact:

```bash
SHA=$(git rev-parse HEAD)
python3 tools/release.py build --output dist
python3 tools/release.py verify-archive \
  --archive "dist/yct-release-${SHA}.tar.gz" \
  --expected-sha "$SHA"
```

Le constructeur refuse un checkout sale, copie uniquement `SOURCE_FILES`,
recherche plusieurs formes de secrets et produit `SOURCE_SHA` plus
`SHA256SUMS`. Aucun fichier `.env`, certificat, clé ou jeton n'entre dans
l'archive.

## 4. Transfert non privilégié

Transférer uniquement `yct-release-<SHA>.tar.gz` vers `/home/bluetouff` avec la
configuration SSH habituelle. Ne jamais transférer `/etc/yct/env` depuis ou vers
le poste de travail.

Sur le serveur, en utilisateur `bluetouff`:

```bash
cd /home/bluetouff
tar -xzf "yct-release-<SHA>.tar.gz"
python3 "/home/bluetouff/yct-release-<SHA>/tools/release.py" verify-dir \
  --directory "/home/bluetouff/yct-release-<SHA>" \
  --expected-sha "<SHA>"
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover \
  -s "/home/bluetouff/yct-release-<SHA>/tests" -v
python3 "/home/bluetouff/yct-release-<SHA>/tools/release.py" verify-dir \
  --directory "/home/bluetouff/yct-release-<SHA>" \
  --expected-sha "<SHA>"
```

Ces commandes ne nécessitent ni `sudo` ni lecture des secrets de production.
La désactivation du bytecode évite d'ajouter des `__pycache__` à la release;
la seconde vérification garantit que le répertoire remis à l'activation est
toujours exactement celui du manifeste.

## 5. Activation transactionnelle

L'utilisateur exécute lui-même l'unique commande privilégiée:

```bash
sudo EXPECTED_SHA=<SHA> \
SOURCE_DIR=/home/bluetouff/yct-release-<SHA> \
/home/bluetouff/yct-release-<SHA>/deploy/activate-release.sh
```

Le script:

1. vérifie le SHA et toutes les sommes de l'artefact, ou le checkout Git propre;
2. sauvegarde backend, calendrier, politique BoJ, unités, configuration, snapshots, vhost et assets français/anglais;
3. conserve les secrets de `/etc/yct/env` en `0600 root:root`, retire les trois anciennes variables BoJ désormais versionnées et n'affiche jamais le fichier;
4. installe le backend et les deux contrats de source avant le front;
5. génère, valide et promeut le snapshot;
6. installe les assets partagés, puis les HTML anglais et français en dernier;
7. teste Apache avant reload;
8. réactive le timer;
9. restaure automatiquement la sauvegarde au premier échec.

La ligne finale `OK` fournit le chemin de sauvegarde. Son SHA doit être celui du
workflow GitHub et de l'artefact transféré.

## 6. Preuve post-déploiement

Depuis le checkout exact:

```bash
python3 verify_live.py --base-url https://yct.l0g.fr/ --bundle-dir .
```

Le vérificateur compare les huit assets (FR, EN, CSS, JS, favicons SVG/ICO, police et licence) au bundle, contrôle CSP, HSTS et cache,
valide `data.json` contre les calendriers, puis recoupe `status.json`. Si Massive
est déclaré frais, il valide aussi `market.json`.

Sur le serveur, sans privilège:

```bash
cat /opt/yct/SOURCE_SHA
systemctl status yct-snapshot.service --no-pager
systemctl list-timers yct-snapshot.timer --no-pager
journalctl -u yct-snapshot.service -n 50 --no-pager
```

Contrôles navigateur:

- référence BCE, différentiel Fed-BoJ, Legacy et TFF correspondent au JSON public;
- les sélecteurs FR/EN sont réciproques, `/en/` reste en anglais après chargement et les deux routes affichent le même snapshot;
- le sélecteur Legacy/TFF change uniquement le graphique de positionnement;
- l'appréciation du yen porte le signe économique correct;
- cinq badges de source sont visibles;
- le spot Massive n'apparaît que s'il est configuré et frais;
- aucune erreur console et aucune requête vers un domaine tiers.

## 7. Rollback

L'activation restaure automatiquement au premier échec. Pour un incident après
une activation réussie, utiliser le chemin de sauvegarde annoncé par le script,
restaurer toutes les surfaces ensemble, puis relancer service, timer et contrôle
Apache. Ne pas restaurer seulement le front ou seulement `data.json`: schéma,
builder, calendrier et vhost forment un contrat unique.

## 8. Installation initiale

Pour une nouvelle machine uniquement:

```bash
sudo useradd --system --no-create-home --shell /usr/sbin/nologin yct
sudo install -d -o yct -g yct -m 0755 /var/lib/yct
sudo install -d -o root -g root -m 0755 /opt/yct /etc/yct /var/www/html/yct
sudo install -d -o root -g root -m 0755 /var/www/html/yct/en /var/www/html/yct/fonts
sudo install -o root -g root -m 0755 build_snapshot.py yct_quality.py verify_snapshot.py /opt/yct/
sudo install -o root -g root -m 0644 config/boj-policy.json /opt/yct/boj-policy.json
sudo install -o root -g root -m 0644 config/source-calendars.json /opt/yct/source-calendars.json
sudo install -o root -g root -m 0600 env.example /etc/yct/env
sudo install -o root -g root -m 0644 deploy/yct-snapshot.service deploy/yct-snapshot.timer /etc/systemd/system/
sudo install -o root -g root -m 0644 web/index.html web/app.css web/app.js web/favicon.svg web/favicon.ico /var/www/html/yct/
sudo install -o root -g root -m 0644 web/en/index.html /var/www/html/yct/en/index.html
sudo install -o root -g root -m 0644 web/fonts/jetbrains-mono-latin-wght-normal.woff2 web/fonts/OFL.txt /var/www/html/yct/fonts/
sudo systemctl daemon-reload
sudo systemctl enable --now yct-snapshot.timer
sudo systemctl start yct-snapshot.service
```

Installer ensuite le vhost, exécuter `apache2ctl configtest`, puis seulement
recharger Apache.

## 9. Maintenance des sources

- CFTC : conserver l'historique des dates de publication couvrant la fenêtre. Avant le [changement du 16 décembre 2026](https://www.cftc.gov/PressRoom/PressReleases/9336-26), un relevé par semaine. À partir de `semiweekly_from`, mercredi pour le lundi et vendredi pour le mercredi, à 15 h 30 à New York. Comparer les publications au [calendrier officiel](https://www.cftc.gov/MarketReports/CommitmentsofTraders/ReleaseSchedule/index.htm), y compris ses omissions et reports. Renseigner `report_date_overrides` pour les reports et jours de collecte fériés (jour ouvré précédent, [règle CFTC p. 8](https://www.cftc.gov/media/14866/JessicaHarris_AgCon2026/download#page=8), [jours fériés fédéraux](https://www.opm.gov/policy-data-oversight/pay-leave/federal-holidays/)). Tester toutes les échéances et renouveler le calendrier avant son expiration.
- Pour chaque série, `expected_as_of` est le minimum exigé après grâce, `released_as_of` le dernier relevé publiable et `calendar_valid_through` la fin de couverture. En cas de rejet de date, comparer `observed_as_of` à ces bornes. Une réponse antérieure à la dernière publication saine ne peut pas la remplacer, même pendant la grâce.
- BoJ: renouveler les fins de réunions. Lors d'une variation de taux ou si la confirmation officielle n'est pas concluante, revoir puis mettre à jour `config/boj-policy.json`, y compris l'empreinte SHA-256 du PDF. Un taux inchangé confirmé automatiquement ne nécessite plus une mise à jour manuelle à chaque réunion. L'empreinte d'un document déjà confirmé reste épinglée dans le dernier snapshot sain, même après la rotation de la liste d'actualités de l'accueil.
- Pour `boj-new-decision`, ouvrir la dernière décision depuis l'index officiel, vérifier le taux **et les notes de date d'effet**, puis mettre à jour le contrat (v1 pour un maintien, v2 pour une transition). Ne jamais appliquer immédiatement un taux futur. Une confirmation HTML concordante d'un taux inchangé n'exige plus de redéploiement à chaque statu quo. Après revue, générer le candidat réel avec la dernière donnée de production copiée dans le répertoire temporaire, valider, puis livrer l'artefact exact. `boj-source-hash` exige de revoir le document modifié; une erreur réseau exige de rétablir la collecte. Les échecs restent visibles dans `status.json` et dans les pastilles FR/EN.
- BCE: TARGET2 est calculé, y compris Vendredi saint, lundi de Pâques, 1er mai, 25 et 26 décembre.
- FRED: API JSON si une clé est présente, puis CSV officiel commun à `DFEDTARL,DFEDTARU` si nécessaire. Un HTTP 200 n'est pas une validation : les colonnes, dates uniques ISO, valeurs finies et dernières dates communes sont contrôlées. Les réponses CSV vides ou de mauvais format et les erreurs réseau/HTTP transitoires partagent au plus trois requêtes CSV dans le budget global. Une borne périmée, future, désynchronisée ou une fourchette incohérente reste bloquante, sans valeur de repli fabriquée. `fred-schema` et `fred-empty` remplacent l'ancien diagnostic trompeur `fred-common-date` pour les réponses sans observations exploitables.
- Massive: `MASSIVE_API_KEY` est optionnelle et exclusivement serveur. Une panne Massive ne bloque pas le snapshot BCE.
- Alertes: `status.json` et l'état systemd sont la base d'un futur moniteur. Aucun service d'alerte externe n'est activé sans choix explicite de destination et de politique de confidentialité.
