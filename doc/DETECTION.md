# Détection du franchissement : principe, mise en place, réglages

## 1. Principe

Un module laser « ligne » trace la ligne de lancer au sol. Le faisceau forme
un **plan** qui part du laser et coupe le sol le long de la ligne. Tout objet
qui traverse ce plan (le pied du joueur) intercepte la lumière :

- au sol, la ligne **disparaît** à cet endroit (ombre) ;
- la lumière tombe sur la chaussure, **plus haut** que le sol ; une caméra
  qui ne regarde pas dans le plan du laser la voit **décalée** par rapport à
  la ligne (parallaxe).

La caméra filme la ligne. Le service la découpe en échantillons tous les
`step` pixels et, autour de chacun, lit une courte fenêtre de
2 × `search` + 1 pixels **en travers** de la ligne. Chaque fenêtre est
moyennée avec celles de ses voisins le long de la ligne (`smooth`, 3 par
défaut) : la ligne s'y additionne au même endroit, le bruit du capteur
s'y moyenne. Calibrée sans personne, chaque fenêtre montre un pic lumineux
à une position connue (le **décalage de référence**) avec un **contraste**
connu (pic moins la **médiane** de la fenêtre : la lumière ambiante
s'annule).

Dans l'image courante, le pic est cherché à ± `tolerance` pixels de sa
position de référence. L'échantillon est **coupé** si son contraste y tombe
sous `visibility` × référence : ligne masquée (ombre), ou lumière partie
plus loin, sur la chaussure.

Un tronçon d'échantillons coupés d'au moins `min_width` de la ligne est un
**franchissement** (`crossed`). Plus de `max_width` de la ligne coupée d'un
coup : `blocked` (caméra masquée, laser en défaut…). L'état est confirmé sur
quelques images (`confirm_frames`, `release_frames`) pour ignorer un
parasite isolé.

Le service ne lit que les **photosites rouges** de la mosaïque de Bayer
(un par cellule 2 × 2), en brut, sans ISP : le laser rouge y garde tout son
contraste, et la lecture coûte un accès mémoire par pixel. Toutes les
grandeurs en pixels de ce document sont dans ce « plan rouge » (demi
résolution : 320 × 240 pour des images 640 × 480).

Coût mesuré sur le PC de développement : **0,22 ms par image** pour 130
échantillons avec `smooth = 3` (0,12 ms sans). Sur le Cortex-A76 de la
ROCK 5C, compter quelques fois plus (non mesuré) : quelques pour cent d'un
cœur à 30 i/s.

Pourquoi la médiane et la recherche près de la référence : la première
version prenait le pic de toute la fenêtre moins son minimum. **En
simulation**, avec un bruit proche de celui de la carte, le pic sautait
sur un pixel de bruit (faux franchissements), et une ligne masquée gardait
un « contraste » de bruit presque normal (pied manqué). Sur la carte, un
`crossed` est resté affiché avec le laser de 5 mW ; sa cause n'a pas été
analysée.

## 2. Mise en place physique

### Laser sur la borne (montage prévu)

Le laser est sur la borne, à environ 75 cm du sol, et projette la ligne à
2,43 m devant la cible : il est à 2,54 m de la ligne, et son faisceau
arrive au sol sous 17°. Le plan du laser descend de la borne jusqu'à la
ligne : un pied qui dépasse la ligne entre sous ce plan et y fait de
l'ombre, et la ligne disparaît au sol à cet endroit. C'est surtout cette
ombre que la détection voit.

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
d'où l'importance de la classe annoncée et du capot. Côté détection, il
faut environ 3 fois la lumière du laser d'essai avec les réglages par
défaut (§ 6, en simulation). 20 mW, c'est 4 fois sa puissance ; le gain
réel dépend de l'ouverture du laser d'essai (inconnue : plus elle était
large, plus on gagne), de la distance et de l'angle au sol. À mesurer sur
la borne.

### Caméra

- **Parallaxe obligatoire.** La caméra ne doit pas regarder dans le plan du
  laser, sinon la lumière renvoyée par la chaussure retombe exactement sur
  la ligne et le pied devient invisible (un test le documente :
  `test_light_sent_back_in_place_is_invisible`). Avec le laser sur la borne,
  une caméra plus haut sur la borne, qui voit la ligne en plongée, convient.
- Décalage visible sur la chaussure : il doit dépasser `tolerance` (2 px)
  dès quelques centimètres de hauteur. Avec la caméra à 1 m de la ligne et
  640 × 480, un pixel du plan rouge vaut environ 3–5 mm au sol ; une semelle
  de 2 cm de haut décale déjà la lumière de plusieurs pixels si la caméra
  voit le plan sous un angle franc.
- La ligne doit **traverser une bonne partie de l'image** (au moins 15 %,
  idéalement de bord à bord avec une marge) : plus d'échantillons, meilleure
  résolution de position.
- Une ligne **plutôt horizontale** ou **plutôt verticale** dans l'image
  convient (le service essaie les deux) ; l'image peut être retournée
  (`hflip`, `vflip`), seul le sens de `pos` change.
- Un **filtre passe-bande** à la longueur d'onde du laser (650 nm) devant
  l'objectif rend la détection indifférente à l'éclairage de la salle. Il
  doit couvrir tout l'objectif (sinon seul un disque au centre de l'image
  reste visible, comme au premier essai). Derrière le filtre, l'image est
  sombre : exposition au maximum (`exposure = max`, défaut), gain à
  monter. Sans filtre, au contraire, exposition courte pour ne voir que le
  laser.
- Les Pi Camera v1.3 standard ont un filtre infrarouge qui coupe vers
  650 nm, juste sur la longueur d'onde du laser ; une version « NoIR »
  recevrait plus de lumière (le passe-bande arrête le reste). Non vérifié
  sur le module de la borne.
- Sol : un sol mat et clair renvoie mieux le laser qu'un sol brillant
  (reflet spéculaire hors de la caméra) ou noir.

## 3. Réglage pas à pas (sur la borne)

```sh
systemctl status udg-throw-line
udg-throw-line laser on
udg-throw-line snapshot
# depuis le PC : scp root@<borne>:/run/udg-throw-line/snapshot.bmp .
```

1. **Cadrage** : sur la capture, la ligne laser doit être nette, entière,
   loin des bords.
2. **Exposition** : par défaut 30 images/s et exposition maximale (33 ms).
   Derrière le filtre, monter le gain : `udg-throw-line camera gain=200`,
   nouvelle capture, recommencer (`camera` sans argument affiche les
   valeurs ; `camera fps=20 exposure=max` allonge encore l'exposition).
   Viser une ligne bien visible (pas saturée en blanc) sur un fond sombre ;
   un laser puissant sans filtre se règle à l'inverse, en raccourcissant
   l'exposition (`camera exposure=300`). La capture est étirée jusqu'à × 16
   quand l'image est sombre : un fond « noir » sur la capture est normal.
   Reporter les valeurs dans `/data/udg-throw-line/udg-throw-line.conf` :

   ```ini
   [camera]
   gain = 200
   ```

   puis `systemctl restart udg-throw-line`.
3. **Calibration**, personne sur la ligne : `udg-throw-line calibrate`.
   Réponse attendue : `usable` proche de `samples`, `contrast` au moins
   0,1 (fraction de la pleine échelle). Une nouvelle capture montre les
   points verts de part et d'autre de toute la ligne ; des points magenta
   signalent des parties non surveillées (trop sombres, reflet…).
4. **Essai** : `udg-throw-line watch`, puis franchir la ligne à plusieurs
   endroits, pied posé et pied levé. Chaque passage doit donner
   `state=crossed` puis `state=clear`.
5. Si la recherche automatique échoue (message `no laser line found`), la
   capture montre où est la ligne : l'imposer avec
   `udg-throw-line calibrate line=x0,y0,x1,y1` (coordonnées normalisées,
   0–1, mesurées sur la capture : x = colonne / largeur, y = ligne / hauteur).

À refaire seulement si la caméra, le laser ou le mode caméra (taille,
retournements) changent ; la calibration est liée à ce mode et le service
refuse une calibration faite dans un autre (journal :
`calibration not used (made for …)`).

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
   carrés). Contrôles : assez de points, étendue d'au moins 15 % de
   l'image, au moins la moitié de la longueur visible. Les extrémités sont
   rognées de `margin` échantillons.
3. Référence : la position de la ligne dans chaque fenêtre est la médiane,
   sur les images, de la position du pic ; puis chaque échantillon est
   mesuré sur chaque image près de cette position (le même code que la
   détection). Il est écarté (« mort ») si son contraste est sous
   `min_contrast`, s'il ne dépasse pas `snr` fois la texture du sol laser
   éteint, si la ligne est au bord de la fenêtre, ou si son contraste varie
   trop d'une image à l'autre (écart type au-delà de (1 − `visibility`) / 2
   de la moyenne : il passerait sous le seuil tout seul de temps en temps).
   Il faut au moins `min_usable` (60 %) d'échantillons utilisables : un
   échec « only N% of the line is usable » sur une ligne visible veut dire
   une ligne trop faible pour le bruit du capteur.

Pendant la surveillance, la référence suit lentement (`adapt`) les
variations douces (laser qui chauffe, lumière qui change, caméra qui bouge
d'un pixel), seulement sur les images où la ligne est entière et seulement
pour les échantillons intacts : un pied immobile n'est jamais appris. Le
contraste de référence reste entre 0,5 × et 2 × la valeur calibrée.

## 5. Paramètres (`[detect]`)

| Clé | Défaut | Effet |
|---|---|---|
| `step` | 2 | pixels entre deux échantillons ; plus petit = plus fin, plus coûteux |
| `search` | 6 | demi-fenêtre en travers ; doit couvrir le tremblement de la ligne mais rester plus court que le décalage sur une chaussure |
| `smooth` | 3 | échantillons moyennés le long de la ligne (impair) ; aide une ligne faible seulement si `min_contrast` est baissé (§ 6), mais deux pieds séparés d'un seul échantillon se confondent ; 1 = sans |
| `tolerance` | 2.0 | le pic est cherché à ± `tolerance` pixels de sa position calibrée ; au-delà, la lumière est « partie » |
| `visibility` | 0.5 | contraste minimal relatif ; plus bas = moins sensible aux variations, mais une ombre partielle passe |
| `min_width` | 0.02 | plus petit tronçon compté (2 % de la ligne : ~2 cm sur 1 m) |
| `gap` | 1 | échantillons intacts tolérés dans un tronçon |
| `max_width` | 0.6 | au-delà : `blocked` |
| `confirm_frames` / `release_frames` | 2 / 5 | anti-rebond |
| `settle_frames` | 4 | images ignorées après allumage du laser |
| `adapt` | 0.002 | vitesse de suivi de la référence (0 = figée) |
| `reverse_position` | no | sens de `pos` |

Changer `step` ou `smooth` impose de recalibrer (le service refuse
l'ancienne calibration) ; changer `search` aussi, en pratique.

## 6. Limites connues

- Pas de parallaxe, pas de détection (§ 2).
- Un pied qui passe **au-dessus** du plan sans le couper (saut) n'est pas vu.
- Lumière ambiante très changeante dans le rouge (soleil direct sur la
  ligne) : `adapt` absorbe les variations lentes, pas un flash ; d'où le
  filtre passe-bande recommandé.
- La latence dépend de la cadence : à 30 i/s, `crossed` part environ
  2 images après le contact (~70 ms + latence du pilote), bien moins que
  la durée d'un lancer.
- **Luminosité minimale du laser.** Mesuré sur la carte le 26/11/2026 avec
  un laser ligne de 5 mW, filtre 650 nm (bande de 40 nm), 30 i/s,
  exposition maximale, gain 400 : ligne à ~20 points au-dessus du fond (sur
  1023), bruit du capteur ~9 sur une image (~6 dans le noir). Avec la
  0.1.0, la recherche automatique a échoué ; une calibration imposée (à
  60 i/s, gain 500) a donné un `crossed` persistant, sans personne sur la
  ligne a priori. En simulation (`floor_noise = 0.012`, écart type ~7),
  5 tirages neufs, 120 images vides et 20 avec un pied par tirage
  (calibrations acceptées ; images non « clear » ; pieds vus) :

  | Ligne / laser d'essai | `min_contrast` 0,04 (défaut), `smooth` 1 ou 3 | 0,005, `smooth = 1` | 0,005, `smooth = 3` |
  |---|---|---|---|
  | × 1 | refusée 5/5 | refusée 5/5 | 2/5 ; 22/240 ; 31/40 |
  | × 1,5 | refusée 5/5 | refusée 5/5 | 5/5 ; 12/600 ; 92/100 |
  | × 2 | refusée 5/5 | 5/5 ; 20/600 ; 94/100 | 5/5 ; 1/600 ; 100/100 |
  | × 3 | 5/5 ; 0/600 ; 100/100 | 5/5 ; 0/600 ; 100/100 | 5/5 ; 0/600 ; 100/100 |

  Avec les réglages par défaut, il faut donc environ **3 fois** le laser
  d'essai. 600 images ne font que 20 s : 0/600 n'exclut pas une image en
  fausse alerte sur 200 (avant l'anti-rebond). Le modèle est simple (bruit
  uniforme, sol fixe) : ce n'est qu'un ordre de grandeur. Un premier chiffre
  de 1,5 fois venait d'un balayage de 15 combinaisons (luminosité ×
  `smooth`) jugé sur les mêmes tirages, après plusieurs essais de mesure et
  de niveau de bruit ; ces tirages neufs ne l'ont pas confirmé.
