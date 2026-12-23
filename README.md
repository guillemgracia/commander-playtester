# Commander playtester

Plays automated 4-player Commander games with your Archidekt decks, using Forge as the rules engine, and shows how each deck performs.

- `web`: the app. Decks on the left, playtests and results on the right. SQLite data in the `data` volume.
- `engine`: runs the Forge games. Only reachable from `web`.

## Deploy with Portainer

GitHub builds both images on every push to `main` and stores them in GitHub's registry (`ghcr.io`). The images are private, like this repository, so Portainer needs a token once.

1. On GitHub, create a [classic token](https://github.com/settings/tokens/new?scopes=repo,read:packages&description=Portainer) with `repo` and `read:packages`.
2. In Portainer, go to **Registries > Add registry > Custom**. URL `ghcr.io`, authentication on, your GitHub username and the token.
3. Go to **Stacks > Add stack > Repository**. Repository URL `https://github.com/guillemgracia/commander-playtester`, reference `refs/heads/main`, compose path `docker-compose.yml`, authentication on, same username and token.
4. Set environment variables if you want something other than the defaults, then deploy.
5. Open `http://<the PC>:8080`.

To update, open the stack and choose **Pull and redeploy** with **Re-pull image** on.

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8080` | Port on the PC |
| `ARCHIDEKT_USER` | `guillemgraciasola` | Whose public decks to load on first start |
| `APP_PASSWORD` | empty | If set, the browser asks for it (any username) |
| `ANTHROPIC_API_KEY` | empty | Turns on the deck chat. [Create a key](https://platform.claude.com/settings/keys); use is billed to it |
| `AGENT_MODEL` | `claude-opus-5-6` | Claude model the chat starts with. The chat has its own picker |
| `WORKERS` | `2` | Games at the same time, about 3 GB of RAM each |
| `AIS` | `heuristic,mc` | Forge's computer players on offer, the first is the default. `mc` looks ahead and is slower |
| `EXTERNAL_AIS` | empty | Your own players, see [engine/README.md](engine/README.md#external-ais) |
| `TZ` | `Europe/Madrid` | Time zone of the daily sync, at 04:00 |

Do not expose the port to the internet. Use it at home or over Tailscale.

## Notes

- Archidekt only lists public decks. Add unlisted ones by link, and private ones as text.
- Your Archidekt collection must be public. It is read in full at most twice a day, which takes a few minutes.
- The chat sends the deck, the cards it looks up and your messages to Anthropic. Everything else stays on the PC.
- Win rates are compared with 25%, an even share in a 4-player game. Forge plays combo and control decks poorly, so compare decks with each other rather than reading the numbers as absolute strength.
- Games over the time limit and failed games are left out of the win rate.

## Develop

```
cd web && pip install -r requirements.txt pytest && python -m pytest -q
docker compose -f docker-compose.yml -f docker-compose.build.yml up --build
```
