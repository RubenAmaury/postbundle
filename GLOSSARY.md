# Glossary

- **Bundle:** a folder with a `post.yaml` and its assets; one per content drop.
- **Asset:** one file in a bundle: a long video, a short, an image, or a text file.
- **Account:** a network plus a named profile defined in the user's config (`youtube:es`, `instagram:brand`).
- **Post:** one asset going to one account, with its metadata, mode and date.
- **Mode:** `draft` (the default), `scheduled` (needs a date) or `public` (explicit only).
- **Held:** a post that waits in the journal, with nothing on the network, until the creator publishes it.
- **Journal:** the local record of every post: idempotency key, network ID, status, link.
