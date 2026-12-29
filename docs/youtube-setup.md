# Connect a YouTube account

postbundle uploads through a Google app that is yours, so you make one once. It is free and takes about ten minutes. Menu names are Google's in December 2026.

## 1. Make the project

1. Create a project at <https://console.cloud.google.com/projectcreate>. Any name works. Google allows one project per tool, so use it only for postbundle.
2. With that project selected, open <https://console.cloud.google.com/apis/library/youtube.googleapis.com> and select **Enable**.

## 2. Set up the consent screen

1. Open <https://console.cloud.google.com/auth/overview> and select **Get started**. Give the app a name and your email, and choose **External** as the audience.
2. In **Audience**, select **Publish app**, so that its status is **In production**. While it says **Testing**, Google ends each login after 7 days.

You do not need Google's verification for your own accounts: apps with fewer than 100 users are exempt. The login page shows a "Google hasn't verified this app" warning instead. It is your own app, so select **Advanced** and continue.

## 3. Make the client ID

1. Open <https://console.cloud.google.com/auth/clients>, select **Create client**, and choose **Desktop app** as the type.
2. Copy the client ID and the client secret now. Google shows the whole secret only once.
3. Put both in `~/.config/postbundle/config.toml`, under the name you want for the account. Several accounts can use the same client:

   ```toml
   [accounts.youtube.es]
   client_id = "your client ID"
   client_secret = "your client secret"
   ```

4. Keep the file to yourself: `chmod 600 ~/.config/postbundle/config.toml`.

## 4. Log in

```sh
postbundle auth youtube --account es
```

The browser opens. Choose the Google account, then the channel, and allow managing YouTube: postbundle needs it to upload, to set thumbnails and to add videos to playlists. The command prints the name of the channel it connected. If that is the wrong one, run it again.

The login is kept in the macOS keychain, never in a file. Check: `postbundle doctor` prints `pass  youtube:es login`.

## 5. Verify the channel (only for custom thumbnails)

YouTube takes your own thumbnails only on a verified account. Check it at <https://www.youtube.com/verify>.

## Limits

- **Uploads:** Google gives a project 100 uploads a day, apart from its other quota. A channel can have a lower daily limit of its own.
- **Everything else** shares 10,000 units a day. Adding a video to a playlist costs about 51 units, setting a thumbnail about 50, and a login 1.
- Both start again at midnight Pacific Time.

## When a login stops working

`postbundle doctor` says which account it is. Run `postbundle auth youtube --account <name>` again. Google ends a login when:

- the app's status is **Testing**, after 7 days;
- it was not used for six months;
- you removed the app at <https://myaccount.google.com/connections>;
- the same Google account logged in to the same client more than 100 times: the oldest login ends.

Google also deletes a client nobody used for six months. It emails you 30 days before.
