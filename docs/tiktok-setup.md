# Connect a TikTok account

postbundle sends videos through a TikTok app that is yours, so you make one once. Menu names are TikTok's in December 2026.

> **Not confirmed yet.** The steps follow TikTok's documentation, but nobody has checked that a draft really arrives in the inbox when it comes from a sandbox app or from one TikTok has not audited. TikTok's upload guide asks for an app approved for the `video.upload` scope, and its sandbox page does not say whether drafts work there.

## What you get

Each video goes to the inbox of your TikTok app as a draft. You open its notification, add the caption and settings, and post it. TikTok's API takes no caption, hashtags or AI label with a draft, so `postbundle status path/to/bundle` shows what to paste and turn on. postbundle never posts to TikTok publicly.

## 1. Make the app and a sandbox

1. Create a developer account at <https://developers.tiktok.com/signup>.
2. Open <https://developers.tiktok.com/apps>, select **Connect an app**, choose an owner and confirm.
3. On the app's page, switch the toggle beside its name to **Sandbox**, select **Create Sandbox**, and give it a name. A sandbox works without TikTok's review.
4. In the sandbox, fill in the app details TikTok marks as required, with **Desktop** as a platform.

## 2. Add the products

1. Select **Add products** and add **Login Kit** and **Content Posting API**.
2. In Login Kit, add this redirect URI for Desktop, exactly as written. The `*` allows any port:

   ```text
   http://127.0.0.1:*/callback/
   ```

3. In **Scopes**, check that `user.info.basic` and `video.upload` are there. postbundle uses the first only to tell you which account you connected.
4. Select **Apply changes**.

## 3. Add your account to the sandbox

In **Sandbox settings**, **Target users**, select **Add account** and log in with the TikTok account that will get the drafts. A sandbox takes up to 10 accounts, and a new one can take an hour to appear.

## 4. Give the app to postbundle

1. Copy the sandbox's **Client key** and **Client secret** from **Credentials**.
2. Put both in `~/.config/postbundle/config.toml`, under the name you want for the account. Several accounts can use the same app:

   ```toml
   [accounts.tiktok.brand]
   client_key = "your client key"
   client_secret = "your client secret"
   ```

3. Keep the file to yourself: `chmod 600 ~/.config/postbundle/config.toml`.

## 5. Log in

```sh
postbundle auth tiktok --account brand
```

The browser opens. Log in to TikTok and allow both permissions. The command prints the name of the TikTok account it connected. If that is the wrong one, log out at <https://www.tiktok.com> and run it again.

The login is kept in the macOS keychain, never in a file. Check: `postbundle doctor` prints `pass  tiktok:brand login`.

## Limits

- **Drafts:** TikTok keeps at most 5 drafts you have not posted in any 24 hours, and refuses the next one.
- **Each upload** has to finish within an hour.
- **Sandbox:** up to 5 sandboxes per app and 10 accounts in each.
- **An app without TikTok's audit** can post directly only to private accounts, visible only to you. postbundle does not post directly, so this does not touch drafts.
- **TikTok's review** turns down apps for private or personal use, and its rules name tools that upload to your own accounts as not acceptable. So expect to stay in the sandbox.

## When a login stops working

`postbundle doctor` says which account it is. Run `postbundle auth tiktok --account <name>` again. A login ends when it was not used for 180 days, when you remove the app in TikTok's settings, or when the keychain could not store the new login that TikTok gives at every use.
