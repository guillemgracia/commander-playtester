# Commander playtester

Plays automated 4-player Commander games with your Archidekt decks, using Forge as the rules engine, and shows how each deck performs.

- `web`: the app. Decks on the left, playtests and results on the right. SQLite data in the `data` volume.
- `engine`: runs the Forge games. Only reachable from `web`.

[STATUS.md](STATUS.md) says what works today, and [TODO.md](TODO.md) what may come later.

## Deploy with Portainer

GitHub builds both images on every push to `main` and stores them in GitHub's registry (`ghcr.io`). The images are private, like this repository, so Portainer needs a token once.

1. On GitHub, create a [classic token](https://github.com/settings/tokens/new?scopes=repo,read:packages&description=Portainer) with `repo` and `read:packages`.
2. In Portainer, go to **Registries > Add registry > Custom**. URL `ghcr.io`, authentication on, your GitHub username and the token.
3. Go to **Stacks > Add stack > Repository**. Repository URL `https://github.com/guillemgracia/commander-playtester`, reference `refs/heads/main`, compose path `docker-compose.yml`, authentication on, same username and token.
4. Add your keys, and any setting you want to change, under **Environment variables**, then deploy. If port 8080 is already in use on the PC, set `PORT` to a free one, such as `8090`. Otherwise neither container starts.
5. Open `http://<the PC>:8080`, or the port you set. The engine loads all cards first, so it can show "starting" for a minute or two.

To update, open the stack and choose **Pull and redeploy** with **Re-pull image** on.

Every setting and key is a variable in [docker-compose.yml](docker-compose.yml). There are two ways to set one:

- **Settings:** set the variable in Portainer, or change the value after `:-` in `docker-compose.yml`. What you set there wins, and the app's Settings page only shows it. Leave it empty to change it in the app.
- **Keys, tokens and the password:** set them in Portainer only. The app doesn't take them, and `docker-compose.yml` is in the repository, so never write them there. Keys you saved in the app before still work until their variable is set; Settings shows which ones, so you can move and remove them.

After a change, choose **Update the stack** in Portainer.

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8080` | Port on the PC, must be free |
| `ARCHIDEKT_USER` | `guillemgraciasola` | Whose public decks to load on first start |
| `ARCHIDEKT_USERS` | empty | More Archidekt users, separated by commas. Choose their decks in the app |
| `SYNC_HOUR` | `4` | Hour of the daily reading of decks and collections |
| `GAME_TIMEOUT_S` | `900` | Seconds after which a playtest game is stopped |
| `VIDEO_CHANNELS`, `VIDEO_DAILY`, `VIDEO_LIMIT`, `VIDEO_TITLE_WORDS`, `VIDEO_TITLE_SKIP`, `VIDEO_MIN_PLAYS`, `VIDEO_MIN_OK`, `VIDEO_PARALLEL`, `VIDEO_REBUILDS` | empty | The YouTube and check settings. Separate channels and words with commas; `VIDEO_DAILY` is `true` or `false` |
| `GATEWAY_URL`, `GATEWAY_KEY` | empty | Address of your own LLM gateway, such as `http://192.168.1.20:8090`, and the key it has for this app. The gateway then picks the model that reads transcripts, and the next three rows are not used |
| `LLM_VENDOR`, `LLM_MODEL` | empty | The AI that reads transcripts: `claude`, `openai`, `gemini`, `openrouter`, `deepseek`, `mistral` or `custom`, and its model |
| `LLM_FALLBACK` | empty | The models that take over when that one reaches its limit, in order: `gemini:gemini-3.8-flash, openrouter:some/model:free` |
| `LLM_TOKENS_MINUTE` | `180000` | With a gateway: how many tokens the app sends per minute, for all games together. Gemini's free limit is 250,000 for each model |
| `CUSTOM_LLM_URL` | empty | Address of your own AI service |
| `GITHUB_UPLOAD`, `GITHUB_REPO`, `GITHUB_BRANCH` | empty | Where finished video games go |
| `OPENAI_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`, `MISTRAL_API_KEY`, `CUSTOM_LLM_KEY` | empty | Keys of the AI vendors you use |
| `CONTENTAPI_KEY`, `TRANSCRIPT_API_KEY`, `SUPADATA_API_KEY`, `SCRAPECREATORS_API_KEY`, `SERPAPI_KEY`, `APIFY_TOKEN` | empty | Keys of the transcript services you use |
| `GITHUB_TOKEN` | empty | Token that uploads finished video games and fetches new versions of the prompts |
| `APP_PASSWORD` | empty | If set, the browser asks for it (any username) |
| `CLAUDE_CODE_OAUTH_TOKEN` | empty | Turns on the deck chat with your own Claude plan, see below |
| `ANTHROPIC_API_KEY` | empty | Turns on the deck chat with an [API key](https://platform.claude.com/settings/keys) instead; use is billed to it |
| `AGENT_MODEL` | `claude-sonnet-5-6` | Claude model the chat starts with. The chat has its own picker |
| `WORKERS` | `2` | Games at the same time, about 3 GB of RAM each |
| `AIS` | `heuristic,mc,score` | Computer players on offer, the first is the default. `mc` looks ahead and is slower; `score` follows [engine/scores.txt](engine/scores.txt) |
| `EXTERNAL_AIS` | empty | Your own players, see [engine/README.md](engine/README.md#external-ais) |
| `TZ` | `Europe/Madrid` | Time zone of the daily sync |

Do not expose the port to the internet. Use it at home or over Tailscale.

## Deck chat with your Claude plan

The chat runs on Claude Code inside the `web` container, limited to this app's own tools: it has no shell and no file access. It counts towards the same limits as your other Claude use, and the chat shows how full they are.

1. On a computer with [Claude Code](https://code.claude.com/docs/en/setup), run `claude setup-token` and approve it in the browser.
2. Paste the token it prints into the stack variable `CLAUDE_CODE_OAUTH_TOKEN` in Portainer and update the stack. It lasts one year.

The token gives access to your plan: keep it in Portainer only. Your plan is for your own use, so do not share the app with other people while it runs on it. For that, use an API key.

## Games from videos

**Settings** in the app holds the YouTube channels and the limits for turning recorded games into data. Keys go in Portainer. **Training data** shows how far each channel is, with its videos and their transcripts. You need:

1. A key of at least one transcript service. Six are supported, each with a free allowance; the app moves to the next when one runs out. Don't add a payment method to those accounts, so they can't charge you.
2. An AI model that reads the transcripts, chosen under **AI models**: Claude with the token of the deck chat, OpenAI, Google Gemini, OpenRouter, DeepSeek, Mistral, or any OpenAI-compatible service, such as Ollama on the same PC. The transcript is sent to the vendor you choose. With your Claude plan, reading one game uses far more than a chat question.
   - With `GATEWAY_URL`, your LLM gateway picks the model instead. The app asks it for the model name `synthesis` when it reads a transcript and `reconstruction` when it rebuilds a game that didn't pass, so the gateway needs rules with those names. Without `reconstruction` it uses `synthesis`, and without `synthesis` the former name `transcripts`. Its stack and notes are kept in the Home Network project, not here. Remove the variable to go back.
   - For Ollama, set `OLLAMA_CONTEXT_LENGTH` to at least 65536 and, on Linux, `OLLAMA_HOST=0.0.0.0`, then use the address `http://host.docker.internal:11434/v1`.
3. For the upload, a GitHub [fine-grained token](https://github.com/settings/personal-access-tokens/new) for this repository only, with **Contents** set to read and write.

On the Training data page, **Start** (or the setting **Work through these channels**) makes the app work. **Pause** stops the fetching, while the AI goes on with the transcripts that are there. **Stop** rests everything until you press Start, also after an update. A transcript or an answer that is on its way is finished and kept. The app does this for every channel:

1. Lists its videos from today back to the first one. TranscriptAPI and ScrapeCreators give titles, Supadata doesn't, and the others can't list. So set a key of one of the first two: without titles, a credit goes to every video.
2. Picks the likely games by title and length. The word lists are for English and Spanish titles, accents don't matter, and a `#` stands for a number. Each channel opens to its videos and how far each one is: transcript, synthesized, judged, and pass or no pass. Select **Transcript** to read it. **Left out** shows the rest, and **Read it** brings one back. Before you start, **List the channels** does only these two steps.
3. Fetches the transcripts: first the series that are surely games, such as Shuffle Up & Play, then the rest, each from the oldest to today. A video counts as having no transcript only when two services say so, and a service that finds nothing three times in a row rests. When all allowances are used up it pauses, tries again every few hours, and goes on where it was. Every transcript is kept in the `data` volume, so none is paid for twice.
4. Looks for new videos once a day. If that costs a credit, it waits until the older games of that channel are fetched.

Every transcript then goes through these stages:

1. **Reading.** The AI reduces it to the game in one request, up to the number of games per day you set.
2. **Checks, without an AI.** The judge, which is plain code, looks for plays that break the rules, too few plays, and more than 15% of turns without a play. What it lets through is played by Forge's rules engine from start to end.
3. **Pass or no pass.** A game doesn't pass when the judge refuses it, or when Forge can't play more than one in ten plays with what the list holds: a card is used that never came into play, or a play is impossible at that moment. What a video never tells in full, such as hands, lands, mana and targets, doesn't count. When Forge itself fails or can't be reached, the judge alone decides and the game's note says so.
4. **Rebuilding.** Only games that don't pass get here, up to 20 a day (**Failed games to rebuild per day**), or when you press **Rebuild it**. First the app checks the game again without the AI. When the game is nearly complete, the AI first gets only what the checks found, which takes one or two requests. When much is missing, or that was not enough, the AI reads the transcript in parts, with the table as it stands at each point and with what the checks found, and has to quote the transcript for every play. A part with suspiciously few plays is read twice. The judge and Forge check the result, and the AI goes through what they could not make fit, at most twice. Here it may add a play that nobody mentions but that must have happened, such as the casting of a creature that attacks. The replay marks such plays, turns that hold nothing else still count as empty, and a game with more than a third uncertain plays doesn't pass. The better of the two readings is kept.

Each stage handles several games at once, four by default (**Games at the same time**, or `VIDEO_PARALLEL`), and no stage waits for another. **Training data** shows every game that is being worked on. With a gateway, all requests share one pace, `LLM_TOKENS_MINUTE`, so that Google's limit per minute holds for all of them. Raise it when your models allow more.

After a limit per day the app tries again with one game every 45 minutes, and goes on with all of them as soon as any model of the rule answers. The gateway only tells what its first model said, so the app can't know whether the others are used up too. **Training data** shows when the first model's limit renews and when the next try is. For a day and a half after such a limit, while transcripts wait, three of four requests go to first readings and one to rebuilding, because a reading takes one request and a rebuild several. **Rebuild it** skips that wait, and **Training data** says how many failed games wait and what for. A game that no model answered doesn't count for the day. An answer that breaks off is asked for again later. When an AI says that a likely game is not a Commander game, a second reading decides, at the earliest after Google's quota renews and mostly after all other transcripts. **Left out** has **Read it** to bring one back. **AI requests** counts what the app asked, for each rule and model; attempts that fail inside the gateway before another model answers can't be seen there.

When the AI's limit is used up, the next model under **When its limit is reached** takes over, and the first one goes on when its limit renews. Without a list of your own, a Gemini model is followed by the other Gemini models that Google gives for free. Each game says which model read it. If a model that stands in fails on a game, the game waits for the first one. When the AI gave back next to nothing for several games, choose a better model and press **Read again** next to their number: they go back in the queue, and their transcripts are not paid for again. Games that are half rebuilt are left alone. These readings don't count towards the number per day.

When an update improves the checks, the games that did not pass go through them once more, without the AI. A game that Forge could not check is checked as soon as Forge can play it.

An AI model that sends nothing for 5 minutes, or takes more than 20 for one answer, is given up: that game waits half an hour and the others go on. After three times in a row all of them wait, because then it is the model. An answer to any game ends that pause.

### Prompts

**Prompts**, linked from Settings and Training data, shows what the AI is told when it reads a transcript, rebuilds a failed game or corrects single plays. You can edit each prompt there. A change is used from the next game on, without a redeploy; a rebuild that has begun keeps the version it began with. Every version stays in the list, so you can go back to an earlier one or to the standard. A prompt without one of the `{{placeholders}}` is refused. The format of the answer is part of the app's code and can't be edited.

New versions also arrive from [web/prompts](web/prompts) in the GitHub repository of the uploads. The app looks there every 15 minutes with `GITHUB_TOKEN`. To add one, put it in a new file such as `synthesis/v3.md` and describe it in `index.json`; never change a version that exists, because the app doesn't fetch it again. `standard` in that file says which version is used by everyone who has not chosen another. Your own choice always stays until you change it.

Each game keeps the versions that read it under `prompts`, also in the training data (`quality` in `matches`). The page shows for every version how many games it read, how many passed, and the average number of plays, lands and empty turns.

You can also upload a transcript yourself, without any transcript service. The app never shows a key. Anyone who can open the app can use them, so set `APP_PASSWORD` if others share your network. What the games contain is in [dataset/README.md](dataset/README.md#games-from-youtube).

## Decks, collections and opponents

- **Settings > Archidekt** lists the Archidekt users the app reads. For each one, choose the decks and switch the collection on or off. The first user is you: only those decks count as yours.
- The left panel groups decks by owner and leaves out the ones marked as theorycrafted in Archidekt.
- Random opponents are EDHREC average decks of the 1,000 most played commanders, and only the ones without a card that Forge lacks or its AI is known to play badly. Every game gets three new ones until 60 have played, and decks that yours has met least go first. For brackets 1 to 3, averages with too many Game Changers are left out, and so are averages made from too few decks.
- **AI 98%** next to a deck means that the playtest AI can play 98% of its cards. 100% means that none is known to cause trouble; the list of such cards is not complete. An exclamation mark means that the commander is one of the problem cards.
- Set a deck's bracket at the top of its page if Archidekt has none. Without it, the app guesses from the number of Game Changers.

## Matches

**Matches** in the left panel lists every finished game that can be watched: your playtests, the games from videos and 43 recorded [mage-bench](https://github.com/GregorStocks/mage-bench) games. The table plays one step per second by default. Drag to move, scroll or pinch to zoom, and select a pile to see its cards.

**Judge**, at the top of a match, scores it: 0 is good, 1 has a simple mistake, 2 has an error that makes the match invalid. It is plain code without any AI, costs nothing, and judges every match by itself; the score also shows in the list. Playtests and mage-bench games are always 0, because Forge and XMage only allow legal plays. In games from videos it checks land drops, timing, mana, attackers, players who are already out, and the cards allowed in each deck. When something in the record could explain a play, it counts as not checked, and the panel says how many plays that were. Select an error to see it on the table.

- Playtests show everything. Those played before this version have no replay.
- mage-bench games have no exile or library order, and a hand is only as recent as that player's last choice.
- Games from videos show only the cards the video made clear.

## Training data

**Training data** in the left panel shows what the matches database holds and downloads it as one SQLite file: every match with its decks, brackets, results, judge scores and plays, for training your own AI. Below that are the YouTube channels, with their progress and every transcript. [dataset/README.md](dataset/README.md) describes it, and [dataset/load_matches.py](dataset/load_matches.py) reads it.

### Reviewing matches yourself

Open a match and select **My review**. Give it a score (0 good, 1 simple mistake, 2 invalid), and write notes about the step on the table or about the whole match: what went wrong, and what would have been better. They are saved with the match in the training data.

## Notes

- Archidekt only lists public decks. Add unlisted ones by link, and private ones as text.
- Your Archidekt collection must be public. It is read in full at most twice a day, which takes a few minutes.
- The chat sends the deck, the cards it looks up and your messages to Anthropic, and reading a video game sends its transcript to the AI vendor you chose. Finished video games go to GitHub. Everything else stays on the PC.
- Win rates are compared with 25%, an even share in a 4-player game. Forge plays combo and control decks poorly, so compare decks with each other rather than reading the numbers as absolute strength.
- Games over the time limit and failed games are left out of the win rate.

## Develop

```
cd web && pip install -r requirements.txt pytest && python -m pytest -q
docker compose -f docker-compose.yml -f docker-compose.build.yml up --build
```
