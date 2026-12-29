# Connect an Instagram account

postbundle posts through a Meta app that is yours, so you make one once. It is free and takes about 20 minutes. Menu names are Meta's in December 2026; Meta moves them often.

You need an Instagram **professional** account (business or creator) linked to a **Facebook Page** you manage. Meta takes a video straight from your Mac only from apps that log in through Facebook, and that login goes through the Page.

## 1. Prepare the Instagram account

1. In the Instagram app, open **Settings**, **Account type and tools**, and switch to a professional account if yours is personal.
2. Link it to your Facebook Page: in the Instagram app, **Edit profile**, **Page**. If you have no Page, create one at <https://www.facebook.com/pages/create>; it can stay empty.

## 2. Make the app

1. Register as a developer at <https://developers.facebook.com/async/registration/> if you have not.
2. Open <https://developers.facebook.com/apps/creation/>. Give the app a name and your email. As the use case choose **Other**, and as the type **Business**.
3. In the app's dashboard, add the products **Instagram** (choose **API setup with Facebook login**) and **Facebook Login for Business**.

You do not need Meta's App Review: an app for accounts you own or manage works with Standard Access. The person who logs in must have a role on the app, and you have one because you made it. If the dashboard shows the app in **Development** mode, switch it to **Live** before you post: Meta says that what an app creates in development can be seen only by people with a role on it.

## 3. Allow the login

1. In **Facebook Login for Business**, **Settings**, add `https://localhost/` to **Valid OAuth Redirect URIs** and save. Nothing has to run at that address.
2. In **Facebook Login for Business**, **Configurations**, select **Create configuration**:
   - access token: **User access token**;
   - assets: **Pages** and **Instagram accounts**;
   - permissions: `instagram_basic`, `instagram_content_publish`, `pages_show_list`, `pages_read_engagement`. If your role on the Page comes from a business portfolio, add `ads_read` too.
3. Copy the **Configuration ID**, and from **App settings**, **Basic**, the **App ID** and the **App secret**.
4. Put them in `~/.config/postbundle/config.toml`, under the name you want for the account. Several accounts can use the same app:

   ```toml
   [accounts.instagram.brand]
   app_id = "your app ID"
   app_secret = "your app secret"
   config_id = "your configuration ID"
   # username = "brand"  # only when one login gives several Instagram accounts
   ```

5. Keep the file to yourself: `chmod 600 ~/.config/postbundle/config.toml`.

## 4. Log in

```sh
postbundle auth instagram --account brand
```

1. The browser opens. Log in to Facebook, and choose the Page and its Instagram account.
2. The browser ends at a page it cannot open, at `https://localhost/`. That is expected: Meta sends a login only to an `https` address. Copy the whole address from the address bar and paste it in the terminal. It works once, and only together with your app secret.
3. The command prints the Instagram account it connected.

The login is kept in the macOS keychain, never in a file. Check: `postbundle doctor` prints `pass  instagram:brand login`.

## Post

- **Drafts and dates:** Instagram's API has neither, so `postbundle post` holds those posts on your Mac and sends nothing. `postbundle publish <bundle ID>/<asset path>@instagram:<name>` makes one public; `post` and `status` print the full command. A post with `mode: public` goes out with `post`.
- **Dates:** once you run `postbundle schedule install`, your Mac publishes each scheduled post at its date ([how it works](https://github.com/RubenAmaury/postbundle/blob/main/README.md#dates)).
- **Edits:** `publish` sends a post only while its text, settings and file are the ones `post` held. After an edit, run `post` again.
- **Reels** go up from your Mac: MP4 or MOV, 3 seconds to 15 minutes, up to 300 MB.
- **Images** go by address, because Instagram's API does not take the file. Put the JPEG (up to 8 MB) somewhere public, and give its `https` address as the asset's `public_url`. It has to open without a login or a redirect, and must be the same image as the file in the bundle: postbundle checks the file, and Instagram fetches the address when you publish.
- **Labels:** `ai_generated` sets Instagram's AI label, and `paid_placement: true` its "Paid partnership" label, without the brand's name.

## Limits

- **Posts:** Meta's guide says 100 posts by API in any 24 hours, and 50 in another place of the same page. Plan for 50. `postbundle doctor` shows how many Instagram says you have used.
- **Uploads:** an upload that is not published within 24 hours is lost at Instagram. postbundle uploads only when it publishes, and uploads again when that time has passed.

## When a login stops working

The login has no end date, so nothing needs refreshing. `postbundle doctor` says when one stopped; then run `postbundle auth instagram --account <name>` again. Meta ends it when you change your Facebook password, remove the app from your Facebook settings, or lose your role on the Page.
