# Glossary

- **Bundle:** a folder with a `post.yaml` and its assets; one per content drop.
- **Asset:** one file in a bundle: a long video, a short, an image, or a text file.
- **Account:** a network plus a named profile defined in the user's config (`youtube:es`, `instagram:brand`).
- **Post:** one asset going to one account, with its metadata, mode and date.
- **Mode:** `draft` (the default), `scheduled` (needs a date) or `public` (explicit only).
- **Held:** a post that waits in the journal, with nothing on the network, until the creator publishes it or its date comes.
- **Missed:** a held post whose date passed by more than an hour. It waits for the creator, who publishes it or gives it a new date.
- **Scheduler:** the launchd agent that runs `postbundle run-due` every 5 minutes, which publishes the held posts whose date has passed.
- **Journal:** the local record of every post: idempotency key, network ID, status, link.
