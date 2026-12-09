# Détection du franchissement : principe, mise en place, réglages

## 1. Principe

Un module laser « ligne » trace la ligne de lancer au sol. Le faisceau forme
un **plan** qui part du laser et coupe le sol le long de la ligne. Tout objet
qui traverse ce plan (le pied du joueur) intercepte la lumière :

- au sol, la ligne **disparaît** à cet endroit (ombre) ;
- la lumière tombe sur la chaussure : selon la géométrie, la caméra la voit
  **décalée** par rapport à la ligne (parallaxe), ou **plus forte** à la
  même place (le bout de la chaussure, face au laser, renvoie plus de
  lumière vers la caméra que le sol).

La caméra filme la ligne. Le service la découpe en échantillons tous les
`step` pixels et, autour de chacun, lit une courte fenêtre de
2 × `search` + 1 pixels **en travers** de la ligne. Chaque fenêtre est
moyennée avec celles de ses voisines le long de la ligne (`smooth`, une part
de la ligne : 8 % par défaut, environ 5 cm d'une ligne de 60 cm). Calibrée
sans personne, chaque fenêtre donne une **position de référence** de la
ligne, au dixième de pixel (barycentre de sa lumière), et une **lumière de
référence** : toute la lumière de la ligne au-dessus de la **médiane** de la
fenêtre (le sol), sommée sur ± `tolerance` pixels autour de sa position.

Dans l'image courante, un échantillon est **coupé** si sa lumière tombe sous
`visibility` × référence (ombre, ou lumière partie plus loin sur la
chaussure), monte au-dessus de `brighter` × référence (lumière renvoyée par
le bout de la chaussure), ou si la ligne s'est déplacée de plus de `shift`
pixel.

Avant ce jugement, le service retire ce qui est **commun à toute la ligne**
(`compensate`) : un pied ne change qu'un tronçon, jamais toute la ligne. Le
déplacement commun est estimé comme une droite le long de la ligne (une
médiane par moitié de ligne : une caméra qui pivote un peu s'annule
aussi) ; c'est ce que fait une secousse du meuble quand une fléchette
frappe, ou un support qui se tasse (sur la borne, le bloc fraîchement
remonté a dérivé de 0,3 pixel en quelques minutes, ce que la compensation
mesure). La variation de lumière commune (médiane) n'est suivie qu'entre
× 0,75 et × 1,33 : une ligne qui s'éteint en entier (laser coupé, caméra
masquée) reste `blocked`.

Un tronçon d'échantillons coupés d'au moins `min_width` de la ligne est un
**franchissement** (`crossed`). Plus de `max_width` de la ligne coupée d'un
coup : `blocked` (caméra masquée, laser en défaut…). L'état est confirmé sur
quelques images (`confirm_frames`, `release_frames`) pour ignorer un
parasite isolé.

Le service ne lit que les **photosites rouges** de la mosaïque de Bayer
(un par cellule 2 × 2), en brut, sans ISP : le laser rouge y garde tout son
contraste. Toutes les grandeurs en pixels de ce document sont dans ce « plan
rouge » (demi-résolution : 960 × 540 en mode 1920 × 1080).

Coût : 0,14 ms par image sur le PC pour une ligne de 97 échantillons ;
**36 % d'un cœur** Cortex-A76 sur la carte à 30 i/s en 1920 × 1080, tout
compris (capture et détection ; 11 % en 640 × 480 avec la 0.2.0).

### Pourquoi cette mesure (essais sur la borne)

Chaque version est née d'un essai :

1. **0.1.0** prenait le pixel le plus brillant de toute la fenêtre moins son
   minimum. En simulation, avec un bruit proche de celui de la carte (laser
   de 5 mW), le pic sautait sur du bruit (faux franchissements) et une ligne
   masquée gardait un « contraste » de bruit presque normal (pied manqué).
2. **0.2.0** cherchait le pic près de sa position calibrée et le comparait à
   la médiane. Avec le laser de 20 mW et la mise au point faite (le
   9/12/2026), la ligne ne faisait plus qu'une rangée d'épaisseur. En
   640 × 480, le capteur **saute des rangées** (mode « regroupé 2×2 puis
   sous-échantillonné ») : la ligne tombait parfois entre deux rangées lues.
   Et même en 1296 × 972 (aucune rangée sautée), un même point de la ligne
   variait d'un facteur 2 à 5 en quelques minutes, personne dans le faisceau
   et rien n'ayant bougé, sans différence visible à l'œil : sans doute le
   **chatoiement** (speckle, le grain qu'une lumière laser fait sur un sol
   rugueux, qui change à la moindre variation du laser ; diagnostic non
   prouvé). La référence figée finissait en `crossed` permanent.
3. **0.3.0** (cette version) : mode 1920 × 1080, lumière sommée en travers
   de la ligne au lieu du pixel le plus brillant, moyenne le long de la
   ligne, référence qui suit les variations lentes, position au dixième de
   pixel. Le seuil `brighter` vient d'une mesure : la pointe 3 cm au-delà
   de la ligne ne déplaçait la lumière que d'un tiers de pixel au plus,
   mais la rendait 2 à 4 fois plus forte sur 7 à 8 cm de ligne.

## 2. Mise en place physique

### Laser sur la borne (montage prévu)

Le laser est sur la borne, à environ 75 cm du sol, et projette la ligne à
2,43 m devant la cible : il est à 2,54 m de la ligne, et son faisceau
arrive au sol sous 17°. Le plan du laser descend de la borne jusqu'à la
ligne. Un pied qui dépasse la ligne entre sous ce plan : la lumière tombe
sur le bout de la chaussure, et la ligne disparaît au sol derrière lui.
Un pied posé juste derrière la ligne, sans la dépasser, n'intercepte rien :
tous les rayons s'arrêtent sur la ligne.

**Ouverture du faisceau.** Longueur de la ligne à 2,54 m selon l'angle :

| Angle | 15° | 30° | 45° | 60° | 90° | 110° |
|---|---|---|---|---|---|---|
| Longueur au sol | 0,67 m | 1,36 m | 2,1 m | 2,9 m | 5,1 m | 7,3 m |

La lumière par centimètre de ligne est inversement proportionnelle à cette
longueur : pour une ligne de 60 cm, 15° est l'angle qui ne gaspille rien.
Un cache devant le laser raccourcit la ligne mais ne rend pas le reste plus
lumineux : il jette la lumière en trop.

**Sécurité.** Plus le faisceau est fermé, plus un œil placé dedans reçoit
de lumière. Estimation grossière pour un laser de 30 mW, à 10 cm de la
sortie (pupille de 7 mm) : environ 8 mW à 15° (classe 3B), 4 mW à 30°,
2 mW à 60° (3R), 1 mW à 90° (limite de la classe 2). Se fier à la classe
annoncée par le fabricant pour l'optique choisie. Un joueur qui ramasse une
fléchette au pied de la borne a les yeux à la hauteur du laser : que le jeu
n'allume la ligne (`laser on`) que pendant les lancers, et prévoir un capot
autour de la sortie.

**Choix retenu (27/11/2026)** : laser ligne 20 mW, 650 nm, 15° (ligne de
67 cm), allumé par le jeu seulement pendant les lancers ; la ligne qui
apparaît montre au joueur qu'il peut lancer. Par la même estimation,
environ 5 mW dans la pupille à 10 cm : à la frontière entre 3R et 3B,
d'où l'importance de la classe annoncée et du capot. Mesuré sur la borne
(9/12/2026), mise au point faite : ligne environ 100 fois au-dessus du
bruit du capteur, très au-delà du minimum (§ 6).

### Caméra

- **Mode 1920 × 1080** (défaut) : le centre du capteur en pleine résolution
  (74 % × 56 % du champ complet), sans regroupement ni rangée sautée,
  30 i/s. La ligne doit tenir dans ce centre : le vérifier avec
  `udg-throw-line-preview --mode 1920x1080`. Sur la borne, la ligne de
  60 cm y couvre environ 17 % de la largeur, soit 0,3 cm par point au sol
  (contre 1,4 cm en 640 × 480).
- **Cadrage** : plus la ligne couvre l'image, plus il y a de points par
  centimètre : meilleure résolution, et plus de grains de chatoiement dans
  chaque moyenne. Rapprocher la caméra ou prendre un objectif au champ plus
  étroit si possible.
- **Mise au point** : caméra nette avec `udg-throw-line-preview` (§ 3),
  mais **laser légèrement défocalisé**. Une ligne parfaitement fine (une
  rangée) est la plus sensible au chatoiement. Essai du 9/12/2026 : laser
  un peu défocalisé, la ligne passe d'une à deux rangées en 1920 × 1080,
  son pic baisse de moitié, sa lumière totale de 20 %, et elle devient
  bien plus stable (3,5 minutes sans personne, voir § 6). Une caméra floue
  n'a pas été essayée.
- **Parallaxe** : la caméra ne doit pas regarder dans le plan du laser,
  sinon la lumière renvoyée par la chaussure retombe exactement sur la
  ligne (un test le documente : `test_light_sent_back_in_place_is_invisible`).
  Sur la borne, la caméra est 25 mm sous le laser : elle voit la ligne
  presque dans ce plan, et la pointe à 3 cm ne déplaçait la lumière que
  d'un tiers de pixel. Inverser caméra et laser ne change rien (même
  écart). Ce qui compte est l'écart vertical entre les deux ; estimation
  du décalage pour une pointe à 3 cm en 1920 × 1080, laser à 75 cm, avec
  l'échelle mesurée sur la borne (un point ≈ 0,35 cm au sol à 2,54 m, soit
  ~1,35 mrad : le module a un champ plus large que la Pi Camera standard ;
  une première estimation supposait 53,5° et donnait des pixels deux fois
  trop forts) : ~0,1 pixel avec 25 mm d'écart (monter tout le bloc ne
  change rien), ~0,65 pixel avec la caméra 20 cm au-dessus du laser,
  ~1 pixel avec 30 cm, ~1,2 pixel avec 40 cm, ~2,7 pixels au-dessus de la
  cible (~1,95 m, à 3,1 m de la ligne). Plus la caméra est haute, plus elle
  voit aussi, à la place de la ligne, le devant de la chaussure non éclairé
  plutôt que le point lumineux (utile pour une chaussure sombre). Garder le
  laser bas : c'est ce qui fait raser le sol au plan du laser près de la
  ligne. Estimations sur une géométrie simplifiée, non mesurées.
- Une ligne **plutôt horizontale** ou **plutôt verticale** dans l'image
  convient (le service essaie les deux) ; l'image peut être retournée
  (`hflip`, `vflip`), seul le sens de `pos` change.
- Un **filtre passe-bande** à la longueur d'onde du laser (650 nm) devant
  l'objectif rend la détection indifférente à l'éclairage de la salle. Il
  doit couvrir tout l'objectif (sinon seul un disque au centre de l'image
  reste visible, comme au premier essai). Avec le 20 mW derrière le filtre,
  le gain 1× (défaut) suffit ; le gain 2× saturait la ligne en
  1920 × 1080.
- Les Pi Camera v1.3 standard ont un filtre infrarouge qui coupe vers
  650 nm ; une version « NoIR » recevrait plus de lumière. Non vérifié sur
  le module de la borne.
- Sol : un sol mat et clair renvoie mieux le laser qu'un sol brillant
  (reflet spéculaire hors de la caméra) ou noir.

## 3. Réglage pas à pas (sur la borne)

1. **Cadrage et mise au point** : arrêter ce qui occupe la caméra et
   l'écran, puis lancer l'aperçu sur l'écran HDMI :

   ```sh
   systemctl stop udg-throw-line udg-game udg-recovery udg-weston
   udg-throw-line-preview --mode 1920x1080     # Ctrl-C pour quitter
   ```

   À gauche l'image entière (le cadre jaune montre la zone agrandie à
   droite), en bas deux barres : NETTETE (tourner l'objectif jusqu'à la
   barre la plus longue, la marque blanche est le meilleur score vu) et
   CADRAGE (part de la largeur couverte par la ligne). Par défaut l'aperçu
   utilise le mode 2592 × 1944 (champ complet, 15 i/s) ; la netteté dépend
   du mode, ne comparer que des valeurs prises dans le même. Puis
   redémarrer ce qui a été arrêté.
2. **Exposition** : par défaut 30 images/s, exposition maximale (33 ms),
   gain 1×. `udg-throw-line snapshot` puis copier
   `/run/udg-throw-line/snapshot.bmp` sur le PC : la ligne doit être bien
   visible sans être blanche. Sinon `udg-throw-line camera gain=32` (ou
   `exposure=600` pour baisser), nouvelle capture ; reporter les valeurs
   dans `/data/udg-throw-line/udg-throw-line.conf` (`[camera]`) puis
   `systemctl restart udg-throw-line`.
3. **Calibration**, personne sur la ligne : `udg-throw-line calibrate`.
   Réponse attendue : `usable` égal ou proche de `samples`. Une nouvelle
   capture montre les points verts de part et d'autre de toute la ligne ;
   des points magenta signalent des parties non surveillées.
4. **Essai** : `udg-throw-line watch`, puis franchir la ligne à plusieurs
   endroits, un geste à la fois. Chaque passage doit donner
   `state=crossed` puis `state=clear`. Laisser aussi tourner plusieurs
   minutes sans personne : aucune alerte ne doit sortir.
5. Si la recherche automatique échoue (message `no laser line found`), la
   capture montre où est la ligne : l'imposer avec
   `udg-throw-line calibrate line=x0,y0,x1,y1` (coordonnées normalisées,
   0–1, mesurées sur la capture : x = colonne / largeur, y = ligne / hauteur).

À refaire seulement si la caméra, le laser ou le mode caméra (taille,
retournements) changent ; la calibration est liée à ce mode, à `step` et à
la moyenne, et le service refuse une calibration faite autrement (journal :
`calibration not used (…)`).

## 4. Calibration : ce que fait le service

1. Laser éteint : `settle_frames` images ignorées (encore dans la file du
   pilote), puis `frames` images ; laser allumé : de même. La moyenne des
   images allumées moins celle des images éteintes ne garde que le laser :
   un tapis rouge ou une affiche s'annulent. Sans laser commutable
   (`backend = none`), le service travaille sur les seules images allumées,
   en retirant la médiane de chaque colonne.
2. Recherche de la ligne : un pic par colonne (ou par rangée), puis un
   ajustement de droite robuste (droites candidates passant par des paires
   de points, celle qui a le plus de points proches, affinée par moindres
   carrés). Les points clairsemés aux extrémités (taches de la scène
   alignées par hasard sur le prolongement de la ligne) sont retirés ; un
   trou à l'intérieur de la ligne reste. Contrôles : assez de points,
   étendue d'au moins 10 % de l'image, au moins la moitié de la longueur
   visible. Les extrémités sont rognées de `margin` échantillons.
   En 1920 × 1080 sur la borne, la recherche automatique a trouvé la ligne
   sans images laser éteint (83 échantillons sur 83 utilisables), là où
   elle échouait en 640 × 480.
3. Référence : la position de la ligne dans chaque fenêtre est la médiane,
   sur les images, de la position du pic ; puis chaque échantillon est
   mesuré sur chaque image près de cette position (le même code que la
   détection). Il est écarté (« mort ») si sa lumière est sous
   `min_contrast`, s'il ne dépasse pas `snr` fois la texture du sol laser
   éteint, si la ligne est au bord de la fenêtre, ou si sa lumière varie
   trop d'une image à l'autre (écart type au-delà de (1 − `visibility`) / 2
   de la moyenne). Il faut au moins `min_usable` (60 %) d'échantillons
   utilisables.

Pendant la surveillance, la référence suit lentement (`adapt`) les
variations douces (chatoiement qui dérive, laser qui chauffe, lumière qui
change, caméra qui bouge d'un pixel), seulement sur les images où la ligne
est entière et seulement pour les échantillons intacts : un pied immobile
n'est jamais appris. La lumière de référence reste entre 0,3 × et 3 × la
valeur calibrée.

## 5. Paramètres (`[detect]`)

| Clé | Défaut | Effet |
|---|---|---|
| `step` | 2 | pixels entre deux échantillons ; plus petit = plus fin, plus coûteux |
| `search` | 6 | demi-fenêtre en travers (la médiane y mesure le sol) |
| `smooth` | 0.08 | part de la ligne moyennée autour de chaque échantillon (0 = sans) ; plus grand = plus stable face au chatoiement, mais deux pieds séparés de moins de la moitié de cette longueur se confondent |
| `tolerance` | 2.0 | demi-largeur, en pixels, où la lumière de la ligne est sommée ; au-delà, la lumière est « partie » |
| `shift` | 0.7 | déplacement de la ligne (pixels, au dixième près) qui coupe l'échantillon ; 0 = sans |
| `visibility` | 0.4 | lumière minimale relative ; une ombre de pied laissait 5 à 30 % |
| `brighter` | 2.0 | lumière maximale relative (0 = sans) ; la pointe à 3 cm donnait 2 à 4 fois plus |
| `compensate` | yes | retire le déplacement et la variation de lumière communs à toute la ligne (secousses, support qui se tasse) |
| `min_width` | 0.04 | plus petit tronçon compté (4 % de la ligne : ~2,4 cm sur 60 cm) |
| `gap` | 1 | échantillons intacts tolérés dans un tronçon |
| `max_width` | 0.6 | au-delà : `blocked` |
| `confirm_frames` / `release_frames` | 2 / 5 | anti-rebond |
| `settle_frames` | 4 | images ignorées après allumage du laser |
| `adapt` | 0.002 | vitesse de suivi de la référence (0 = figée) |
| `reverse_position` | no | sens de `pos` |

Changer `step` ou `smooth` impose de recalibrer (le service refuse
l'ancienne calibration) ; changer `search` ou `tolerance` aussi, en
pratique.

## 6. Essais et limites connues

**Essais sur la borne (9/12/2026, version 0.3.0, laser 20 mW toujours
allumé, `backend = none`).** Mode 1920 × 1080, calibration automatique :
83 échantillons sur 83. Deux minutes sans personne : aucune alerte. Images
brutes rejouées dans le code de détection : la pointe 3 cm au-delà de la
ligne, au milieu, est vue sur 16 images sur 16 (de 42 à 54 % de la ligne)
avec `brighter = 2` ; 6 sur 16 avec 2,5 ; 1 sur 16 avec 3 ; 0 sur 16 sans
ce seuil. Les 8 images sans pied du même enregistrement : aucune alerte.
C'est un seul placement de pied et une demi-seconde d'images ; le seuil 2
avait été choisi avant ce test. Avec la 0.2.0 en 640 × 480 : la pointe à
10 cm coupait nettement la ligne, celle à 3 cm ne changeait rien de
visible, et un pied posé 3 s sur la ligne n'avait donné qu'une alerte de
0,5 s.

**En direct (0.3.0, même jour)**, un geste à la fois, chacun tenu environ
5 s. Laser net : 11,7 minutes sans personne sans alerte ; pointe à 3 cm au
milieu vue deux fois (7,8 s et 5,1 s, de 42 à 56 % de la ligne) ; pointe à
10 cm vue (8,2 s) ; pied posé à plat sur la ligne vu (14,9 s, de 46 à
63 %) ; pointe à 3 cm près d'un bout vue (85-93 %), mais l'alerte
clignotait (5 retours brefs à `clear` en 3 s). Une alerte de 0,17 s à
16-21 % reste inexpliquée (sans doute le joueur qui arrivait vers la
ligne). Laser légèrement défocalisé, recalibré : 1 minute sans personne
sans alerte ; pointe à 3 cm au milieu vue (6,7 s, de 47 à 58 %) ; pointe à
3 cm près du même bout vue en une seule alerte de 5,9 s (82-88 % : peut-être
moins près du bout que la première fois). Une seule paire de chaussures,
un essai par geste.

**Trois chaussures (même jour, lumière normale de la pièce, laser
légèrement défocalisé, réglages par défaut)**, un geste à la fois, pointe
au milieu de la ligne, tenue environ 5 s :

| Chaussure | Pointe à 3 cm | Pointe à 10 cm |
|---|---|---|
| Première paire (essais ci-dessus) | vue (6,7 s) | vue (8,2 s, laser net) |
| Noire mate | **pas vue** | vue de justesse : 4 alertes de 0,4 à 2 s en 6 s, tronçon de 44 à 48 % |
| Blanche brillante | **pas vue** | vue (9,0 s, de 42 à 54 %) |

Ces chaussures étaient seulement posées : leur pointe, relevée, ne
touchait pas vraiment le sol, et près de la ligne le plan du laser n'est
qu'à quelques millimètres du sol. Refait avec la pointe bien appuyée
(bloc caméra + laser un peu remonté, recalibré) : blanche brillante à
3 cm **vue** (6,2 s, de 48 à 54 %), noire mate à 3 cm **toujours pas
vue**. Images brutes de la noire comparées à une image vide prise juste
après : la lumière de la ligne tombe à 45-50 % sur environ 2,5 cm
seulement (là où la pointe dépasse), soit après la moyenne sur 8 % de la
ligne (~4,5 cm) une baisse d'environ 25 %, du même ordre que les
variations du chatoiement. Au même moment, toute la ligne s'était décalée
de 0,3 pixel entre deux images vides à quelques minutes d'écart : le bloc
fraîchement remonté bougeait encore.

La pointe à 3 cm n'était donc vue que grâce au seuil `brighter`, et
seulement parce que la première chaussure renvoyait plus de lumière que le
sol. Une chaussure noire mate (qui absorbe) ou blanche brillante (qui
renvoie la lumière comme un miroir, ailleurs que vers la caméra) ne la
rend pas plus forte, et la caméra, à 25 mm du laser, ne voit ni décalage
ni ombre (§ 2, Caméra). Sur 4 heures de fonctionnement, aucune fausse
alerte en l'absence de personnes (130 minutes d'affilée sans alerte) ; les
rafales d'alertes correspondaient à des passages devant la borne.

Stabilité sans personne (3,5 minutes chacun, mesure toutes les 30 s, pic
au-dessus du sol, un point sur quatre) :

| | Point seul : pire baisse | pire écart max/min | Moyenne sur 5 cm : pire baisse | pire écart |
|---|---|---|---|---|
| Laser net (gain 2×, quelques points saturés) | 0,20 | 4,96 | 0,43 | 2,35 |
| Laser légèrement défocalisé (gain 1×) | 0,50 | 2,11 | 0,80 | 1,28 |

**Limites :**

- **Montage actuel (caméra à 25 mm du laser) : une pointe qui dépasse de
  quelques centimètres n'est vue que si la chaussure renvoie plus de
  lumière que le sol.** Chaussures noire mate et blanche brillante : pointe
  à 3 cm pas vue, pointe à 10 cm vue (de justesse pour la noire). Remède
  attendu, non essayé : écarter nettement la caméra du laser
  verticalement (40 cm et plus, ou au-dessus de la cible), pour que la
  lumière tombée sur la chaussure se décale d'un pixel ou plus dans
  l'image et que la caméra voie le devant de la chaussure non éclairé à la
  place de la ligne (estimations, § 2), quelle que soit la chaussure.
- Un pied qui reste **au-dessus** du plan du laser sans le couper (pied
  levé au-dessus de la ligne) n'est pas vu : près de la ligne, ce plan n'est
  qu'à quelques millimètres du sol.
- **Chatoiement** : un même point de la ligne peut varier d'un facteur 2 à
  5 en quelques minutes. Moyennes sur 3 minutes en 1920 × 1080 (un point
  sur quatre seulement) : pire baisse 0,43 de la valeur de départ sur 5 cm,
  0,57 sur 10 cm, 0,99 sur 20 cm. La moyenne `smooth` et le suivi `adapt`
  sont là pour ça, et un laser légèrement défocalisé réduit nettement les
  pires variations. Essai le plus long sans personne : 11,7 minutes, sans
  alerte ; plusieurs heures de jeu avec des joueurs autour restent à voir.
- Lumière ambiante très changeante dans le rouge (soleil direct sur la
  ligne) : `adapt` absorbe les variations lentes, pas un flash ; d'où le
  filtre passe-bande.
- La latence dépend de la cadence : à 30 i/s, `crossed` part environ
  2 images après le contact (~70 ms + latence du pilote).
- **Luminosité minimale du laser** (simulation, `floor_noise = 0.012`, bruit
  proche de celui mesuré sur la carte avec le laser de 5 mW, 5 tirages
  neufs, 120 images vides et 20 avec un pied de 8 % de la ligne par tirage ;
  calibrations acceptées ; images non « clear » ; pieds vus), mesure 0.3.0 :

  | Ligne / laser de 5 mW | `min_contrast` 0,04 (défaut) | 0,005, `smooth = 0` | 0,005, `smooth = 0.08` |
  |---|---|---|---|
  | × 1 | refusée 5/5 | refusée 5/5 | 5/5 ; 0/600 ; 78/100 |
  | × 1,5 | refusée 5/5 | 2/5 ; 16/240 ; 32/40 | 5/5 ; 0/600 ; 94/100 |
  | × 2 | refusée 5/5 | 5/5 ; 1/600 ; 93/100 | 5/5 ; 0/600 ; 97/100 |
  | × 3 | 5/5 ; 0/600 ; 100/100 | 5/5 ; 0/600 ; 100/100 | 5/5 ; 0/600 ; 100/100 |

  Avec les réglages par défaut, il faut environ 3 fois la lumière du laser
  de 5 mW ; le 20 mW mis au point en donne bien plus (§ 2). 600 images ne
  font que 20 s, et le modèle est simple (bruit uniforme, sol fixe, pas de
  chatoiement) : un ordre de grandeur seulement. Un premier chiffre de
  1,5 fois (0.2.0) venait d'un balayage jugé sur les mêmes tirages que ceux
  utilisés pour développer la mesure ; des tirages neufs ne l'avaient pas
  confirmé.
