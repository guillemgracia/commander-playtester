# LLM gateway

One service that holds the connections to all AI models, for this app and any other. An app asks for a name that says the purpose, such as `transcripts`. The gateway decides which model answers, and takes the next one when a limit is reached. It is [Bifrost](https://github.com/maximhq/bifrost) 2.9.2 with our settings, and it runs apart from the playtester, for example on a Raspberry Pi 5.

**This stack belongs to the project "Home Network"**, which looks after the gateway and the machine it runs on. This copy is what the playtester was tested with. Make changes there first.

## Install

1. In Portainer, on the machine that will run it: **Stacks > Add stack**, name `llm-gateway`, and paste [docker-compose.yml](docker-compose.yml).
2. Add these environment variables. The stack doesn't start without the first three.

| Variable | Value |
|---|---|
| `ADMIN_PASSWORD` | A long password of your own, for the gateway's page. The user is `admin`, or `ADMIN_USER` |
| `PLAYTESTER_KEY` | The key of the playtester. It must start with `sk-bf-`. This makes one: `echo "sk-bf-$(openssl rand -hex 24)"` |
| `GEMINI_API_KEY` | From [Google AI Studio](https://aistudio.google.com/apikey) |
| `PORT` | Only if 8090 is taken |

3. **Deploy**, wait a minute, and open `http://<address of the machine>:8090`. It must ask for the user and password.

The first start needs the internet, because Bifrost loads its list of models from getbifrost.ai.

## Use

- **Connect an app:** an OpenAI-compatible address, `http://<address of the machine>:8090/v1`, with the app's key as the API key and the purpose as the model.
- **The playtester:** set `GATEWAY_URL` to `http://<address of the machine>:8090` and `GATEWAY_KEY` to the value of `PLAYTESTER_KEY`, in the variables of the playtester's stack.
- **Another app:** make a virtual key for it on the page, with the providers and models it may use. Give each app its own key.
- **Another purpose, or other models:** routing rules on the page. The rule `transcripts` shows how: a condition on the model name, a target, and the fallbacks in order.
- **Another vendor:** add it with its key under the providers.

The playtester's key only allows the Gemini models that Google gives for free, and OpenRouter models that end in `:free`. To let it use a paid model, add the model to its virtual key as well as to the rule. Gemini charges for these models too if billing is on for the Google project of the key.

## Good to know

- What you change on the page stays, also after an update, until the same part changes in `docker-compose.yml`.
- Only use it inside your home network: it has no HTTPS. Do not open its port on the router.
- It logs which model answered and how many tokens it took, for 30 days, but not the texts.
- Update by hand, by changing the version and its `sha256` in `docker-compose.yml`. Version 3 replaces routing rules with routers, so read its migration guide first.
- Tested on a PC processor with stand-ins for Google. The image for the Raspberry Pi is the official one, and was not tested by us.
