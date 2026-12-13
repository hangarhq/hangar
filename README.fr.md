# Hangar : micro VM souveraines

[![MCP Registry](https://img.shields.io/badge/MCP_Registry-io.github.hangarhq%2Fhangar-blue)](https://registry.modelcontextprotocol.io/v0/servers/io.github.hangarhq%2Fhangar/versions/latest) [![npm downloads](https://img.shields.io/npm/dm/@gethangar/mcp?label=npm%20downloads)](https://www.npmjs.com/package/@gethangar/mcp)

English version: [README.md](README.md).

Kit de démarrage pour faire tourner des micro VM Firecracker sur la machine locale (CPU uniquement, les GPU ne servent pas).
Tout est open source et hébergé chez nous : aucune dépendance à un service américain à l'exécution.

**Statut : validé sur une vraie machine** (Ryzen 7 5800X, 128 Go, Ubuntu 24.04, Firecracker 1.18, le 8 décembre 2026).

| Mesure | Sans jailer | Avec jailer (0,5 vCPU) |
| --- | --- | --- |
| Démarrage jusqu'à SSH | ~1,25 s | ~2,3 s |
| 100 VM de 1 Go en marche | 11 Go de RAM hôte | 11 Go de RAM hôte |
| Pause + reprise | 12 ms | 13 ms |
| Réveil après hibernation | 12 ms | 22 ms |
| Hibernation (snapshot 1 Go) | ~1,6 s | ~2,6 s |
| Création complète avec ZDR (volume chiffré), image avec Docker | | ~3,1 s (dont ~0,8 s de copie du disque) |

Voir aussi [ROADMAP.md](ROADMAP.md).

## Prérequis

- Linux x86_64 (Ubuntu 22.04 ou 24.04), virtualisation activée dans le BIOS (`/dev/kvm` présent).
- Accès root. Idéalement 64 à 128 Go de RAM pour viser 50 à 100 micro VM.
- Le stockage 20 To : monter le dossier de travail dessus (`WORKDIR=/srv/microvm`), en XFS ou btrfs pour que la copie des disques soit instantanée (reflink).

## Démarrage (environ 30 minutes)

```bash
sudo ./setup-host.sh enp5s0          # interface réseau sortante (ip route | grep default)
sudo ./build-images.sh               # noyau + rootfs Ubuntu 24.04
sudo python3 microvm_api.py client add bench --admin   # affiche la clé une seule fois
sudo systemctl start hangar-api      # service installé par setup-host.sh (jailer + ZDR actifs)
MICROVM_API_KEY=mvm_... ./bench.sh 10
```

Réglages du service : `/etc/hangar/api.env` (jailer et ZDR actifs par défaut), puis `sudo systemctl restart hangar-api`. Attention : avec le ZDR, redémarrer l'API efface toutes les VM en cours.

## Ce que fait chaque fichier

| Fichier | Rôle |
| --- | --- |
| `setup-host.sh` | Vérifie KVM, installe Firecracker, crée la clé SSH, configure nftables (Internet coupé par défaut pour les VM), coupe le swap, installe le service `hangar-api` |
| `build-images.sh` | Construit le rootfs Ubuntu depuis le miroir français et récupère le noyau invité |
| `microvm_api.py` | API HTTP : créer, exécuter, mettre en pause, hiberner (snapshot disque, RAM libérée), reprendre, détruire ; hibernation auto après 10 min d'inactivité, destruction après 30 min ; clés API par client avec quota de VM simultanées ; compteur d'heures-VM par client (SQLite) |
| `npm/hangar-mcp/` | Paquet npm `@gethangar/mcp` : serveur MCP sans dépendance pour Claude Code, Cursor, Le Chat (`npx -y @gethangar/mcp`) |
| `mcp_server.py` | Ancien serveur MCP en Python, remplacé par le paquet npm |
| `bench.sh` | Mesure démarrage, densité, pause/reprise |
| `dashboard.html` | Tableau de bord d'exploitation servi sur `/dash` : RAM, CPU, disque, VM et clients ; données réservées aux clés admin |
| `Caddyfile` | HTTPS devant l'API (`https://api.usehangar.ai`), certificat automatique |
| `tests/` | Tests pytest de l'API sur un hôte simulé (aucun root ni KVM nécessaire) |

## Isolation par le jailer (`MICROVM_JAILER=1`)

Chaque VM est lancée par le `jailer` Firecracker (installé par `setup-host.sh`) :

- **chroot** `$WORKDIR/jail/firecracker/<id>/root` : noyau en lien dur, disque, configuration, snapshots ; Firecracker ne voit rien d'autre ;
- **utilisateur dédié** : uid = gid = `JAILER_UID_BASE` (100000) + numéro de slot, un par VM ; le tap lui appartient ;
- **cgroup v2** `/sys/fs/cgroup/microvm/<id>` avec `cpu.max` : `vcpus` accepte des fractions (0,5 par défaut en mode jailer, `DEFAULT_VCPUS` pour changer). Firecracker reçoit `ceil(vcpus)` vCPU et le cgroup plafonne le temps CPU à `vcpus` cœurs.

Au démarrage, l'API active le contrôleur `cpu` pour le cgroup parent. Le chroot doit être sur le même système de fichiers que `images/` (liens durs, reflink). Sans jailer, `vcpus` doit être un entier.

## Zéro rétention des données client (ZDR, `MICROVM_ZDR=1` par défaut)

Ce qui tourne dans une VM n'est conservé nulle part une fois la VM détruite :

- **Volume chiffré par VM** (dm-crypt, AES-XTS 512 bits) : disque, RAM hibernée, console et configuration y vivent. La clé est tirée au hasard, passée à `cryptsetup` par stdin, jamais écrite sur disque ni gardée par l'API ; seul le noyau la détient tant que la VM existe. À la destruction, le volume est fermé et son fichier supprimé : ce qui reste sur le NVMe est illisible (effacement cryptographique).
- **Pas de swap** sur l'hôte (`setup-host.sh` le coupe ; l'API refuse de démarrer sinon) : la RAM des VM ne peut pas être écrite en clair hors de leur volume.
- **Pas de core dump** des processus Firecracker (leur mémoire est celle de la VM).
- **Aucune commande ni sortie journalisée** : le journal HTTP ne contient que la méthode et le chemin.
- **Arrêt, redémarrage ou crash de l'API** : aucune VM ne lui survit. À l'arrêt, l'API détruit toutes les VM et enregistre leur usage ; après un plantage, le service fait le ménage (`microvm_api.py cleanup`) avant de repartir. Les mises à jour automatiques (`needrestart`) ne relancent jamais le service.

Conservé : les métadonnées de facturation (client, identifiant de VM, RAM, vCPU, dates, durée de fonctionnement) et le journal HTTP (méthode, chemin, code). Vérifié sur le serveur : un marqueur écrit dans le disque et la RAM d'une VM hibernée est visible dans le volume monté, absent du fichier chiffré brut, absent de tout autre fichier du serveur.

## Contenu d'une VM

Ubuntu 24.04 minimal, root, disque de 8 Go (fichier creux), Python 3 avec pip et venv, git, curl, build-essential (gcc, make), Node.js 24 LTS avec npm, et Docker (moteur, Compose, Buildx). Docker démarre à la première commande `docker` : une VM qui ne s'en sert pas ne paie ni temps de démarrage ni mémoire. Vérifié sur le serveur : `docker run`, `docker build`, port publié, `docker compose` à deux services, et un conteneur qui continue de tourner après hibernation et réveil.

## Réseau des VM

- Internet coupé par défaut ; `"internet": true` à la création l'ouvre pour cette VM.
- Une VM ne peut joindre ni les autres VM ni l'hôte lui-même (SSH, API) : seules passent les réponses aux connexions que l'hôte ouvre vers elle.
- Le port 25 sortant est fermé (pas d'envoi de courrier direct depuis une VM).

## Clients et clés API

Chaque client a sa clé (stockée hachée en SHA-256 dans `usage.sqlite`) et un quota de VM simultanées (défaut `DEFAULT_CLIENT_MAX_VMS=5`). Les VM hibernées comptent dans le quota. Un client ne voit que ses VM et son usage ; un client `--admin` voit tout, sans quota par client (seul `MAX_VMS` s'applique).

```bash
sudo python3 microvm_api.py client add acme --max-vms 5   # affiche la clé une seule fois
sudo python3 microvm_api.py client list
sudo python3 microvm_api.py client quota acme 10
sudo python3 microvm_api.py client rotate acme            # nouvelle clé, l'ancienne cesse de marcher
sudo python3 microvm_api.py client revoke acme
curl -H "Authorization: Bearer mvm_..." http://127.0.0.1:8080/me
```

Réponses : 401 clé absente ou invalide, 429 quota du client atteint, 503 serveur plein.

## Liste d'attente

Le formulaire du site envoie l'e-mail à `POST /waitlist` (seule route publique qui écrit). On garde l'e-mail, la page d'origine et la date, rien d'autre : l'adresse IP ne sert qu'en mémoire pour limiter à 5 demandes par heure, et l'e-mail n'est jamais journalisé. Les origines autorisées se règlent avec `WAITLIST_ORIGINS`. Pour voir les inscrits : `sudo python3 microvm_api.py waitlist`, ou `GET /admin/waitlist` avec une clé admin.

## Tests

Tournent sur n'importe quel poste (macOS compris) : Firecracker est remplacé par un faux serveur sur socket Unix, `ip`, `nft`, `cp` et `ssh` sont interceptés.

```bash
python3 -m venv .venv && .venv/bin/pip install pytest
.venv/bin/pytest -q
```

## Test de densité (8 décembre 2026)

250 VM en marche en même temps sur le serveur (16 threads, 128 Go), sans surallocation, sans ballooning ni KSM. Chaque VM a 1 Gio et 0,5 vCPU, Internet ouvert, jailer et ZDR actifs. Session jouée dans chaque VM : clone de `pallets/click`, environnement virtuel, `pip install`, suite de tests. Ensuite 90 s d'attente, avec une petite commande toutes les 30 s par VM. Script : `bench_density.py`, lancé avec `MAX_VMS=260` et l'hibernation automatique désactivée.

| VM en marche | RAM prise sur l'hôte | RAM réelle par VM (médiane) | CPU de l'hôte en attente | Commande légère (p95) | Réveil après hibernation | Démarrage (`boot_ms`) | Création complète |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 50 | 15,7 Go | 314 Mio | 2,1 % | 232 ms | 24 ms | 2,27 s | 2,89 s |
| 100 | 28,2 Go | 314 Mio | 4,1 % | 229 ms | 24 ms | 2,27 s | 2,89 s |
| 150 | 40,7 Go | 314 Mio | 5,9 % | 227 ms | 24 ms | 2,27 s | 2,90 s |
| 200 | 53,3 Go | 314 Mio | 7,7 % | 227 ms | 25 ms | 2,27 s | 2,89 s |
| 250 | 65,8 Go | 314 Mio | 9,4 % | 224 ms | 34 ms | 2,27 s | 2,90 s |

- 250 sessions réussies sur 250, aucune création en échec. Durée d'une session : 33 s en médiane à tous les paliers (50 sessions lancées par vagues de 25).
- Reprise après pause : 0,8 ms. Réveil après hibernation, commande comprise : environ 275 ms de bout en bout.
- À 250 VM il reste 58 Go de RAM disponibles. Chaque VM consomme 0,2 % d'un cœur en attente.
- Disque : 1,3 Go par VM (326 Go à 250 VM), soit la copie de l'image plus ce que la session écrit.
- Non mesuré : le pic de CPU pendant 250 sessions simultanées, des sessions longues qui remplissent la mémoire de la VM, et la tenue au-delà de 250.

## Limites connues

- Le disque de base (900 Mo réels) est copié en entier à chaque création, soit ~0,8 s : à remplacer par un instantané en copie sur écriture.
- 100 VM qui rempliraient leurs 8 Go dépasseraient le disque du serveur : pas encore de quota disque global.
- Docker tire ses images de Docker Hub (service américain) par défaut : c'est le choix du client, à documenter, ou proposer un miroir.
- L'usage d'une VM n'est enregistré qu'à sa destruction : après un plantage de l'API (pas un arrêt normal), les VM en cours ne sont pas facturées.
- Certificat HTTPS délivré par Let's Encrypt (autorité américaine, qui ne voit que le nom de domaine) : passer à une autorité européenne pour la version souveraine.
- Pas de limite mémoire par cgroup (`memory.max`) : à ajouter avec le ballooning.
- Noyau invité téléchargé depuis le bucket public du projet Firecracker : pour la version souveraine, le compiler nous-mêmes.
- Pas de surallocation RAM (ballooning) : étape suivante pour viser 200 VM par serveur. L'hibernation sur disque libère déjà la RAM des VM inactives.
- Clés de chiffrement éphémères (ZDR) : pas de BYOK pour l'instant ; une VM ne survit pas à un redémarrage de l'API.
- Exécution via SSH : simple mais ~100 ms par commande ; à remplacer par un agent vsock plus tard.
