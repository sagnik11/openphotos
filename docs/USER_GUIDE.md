# OpenPhotos user guide

> **Built at Autter**, the code security and vulnerability management platform.

This guide shows you how to use OpenPhotos day to day: uploading, browsing, albums, sharing with people, downloading and the trash. For the full list of what OpenPhotos can do, see [FEATURES.md](./FEATURES.md). To install your own server, see [self-hosting.md](./self-hosting.md).

## Contents

1. [Before you start](#1-before-you-start)
2. [First-time setup (owner)](#2-first-time-setup-owner)
3. [Signing in](#3-signing-in)
4. [Uploading photos](#4-uploading-photos)
5. [Browsing and viewing](#5-browsing-and-viewing)
6. [Selecting photos](#6-selecting-photos)
7. [Albums](#7-albums)
8. [Sharing an album](#8-sharing-an-album)
9. [Albums shared with you](#9-albums-shared-with-you)
10. [Downloading](#10-downloading)
11. [Trash](#11-trash)
12. [Storage used](#12-storage-used)
13. [Inviting people to the server](#13-inviting-people-to-the-server)
14. [Your account](#14-your-account)
15. [Troubleshooting](#15-troubleshooting)
16. [Privacy: what to know](#16-privacy-what-to-know)

---

## 1. Before you start

OpenPhotos runs on a server you control. The person who installs it is the **owner**. Everyone else joins by invitation. You need:

- **To use it:** a modern browser (Chrome, Edge, Firefox or Safari, on a computer or phone) and an account on the server.
- **To run it:** a domain name, a storage bucket (S3, Google Cloud Storage or any S3-compatible store such as Cloudflare R2), and either a server with Docker ([self-hosting.md](./self-hosting.md)) or a Cloudflare account on the Workers Paid plan ([deploy-cloudflare.md](./deploy-cloudflare.md)).

## 2. First-time setup (owner)

After the first start (`docker compose up`, or the first deploy on Cloudflare), open your domain in a browser. The setup wizard walks you through four steps:

1. **Setup token.** Paste the one-time token from your server's `.env` (`OPENPHOTOS_SETUP_TOKEN`; on Cloudflare, the Worker secret of that name). This proves you are the person who installed it.
2. **Owner account.** Enter your name, email and a password.
3. **Recovery kit.** OpenPhotos creates the master key that encrypts your photos and shows a **recovery kit** once.
   - Save it somewhere safe and offline, such as a password manager or a printed copy in a drawer.
   - Type back the groups it asks for to confirm you saved it.
   - **Without the recovery kit and the key file on your server, your photos cannot be decrypted. Nobody can recover them for you.**
   - On Cloudflare the kit was created before the first deploy ([deploy-cloudflare.md, step 6](./deploy-cloudflare.md#6-create-the-master-key)), so the wizard only asks you to type back two of its groups.
4. **Storage.** Connect your bucket.
   - Enter the provider, bucket name, region or endpoint, and access keys.
   - The wizard tests reading, writing, deleting and common misconfigurations before it saves anything.
   - It also stores a copy of your encryption keys in the bucket, locked with the recovery kit. If the server's database is ever lost, the kit and these copies can still open your photos. Never delete the bucket's `keys/` and `meta/` folders. **Admin > Storage** shows whether every key has its copy.
   - Once a day, and sooner after a large upload or many edits, it also stores an encrypted copy of its database there (albums, tags, accounts), under `backups/`. **Admin > Storage** shows the last good one.
   - **Admin > Storage** also shows how long the database and the bucket take to answer the server. Over about 100 ms to the database, every page waits noticeably for it. On Cloudflare the server can be [moved closer](deploy-cloudflare.md#where-the-server-runs).
   - With the bucket and the recovery kit you can get every original back on your own computer, even if the server is gone: see [Get your files back without the site](./deploy-cloudflare.md#23-get-your-files-back-without-the-site).

When the wizard finishes you land in your empty library, ready to upload.

> **Tip:** finish setup before uploading. Photos uploaded while setup is still incomplete wait and are processed as soon as it finishes.

## 3. Signing in

- Sign in with your email and password, or with a **passkey** if you added one (see [Your account](#14-your-account)).
- **Forgot your password?** Click **Forgot password?** under the sign-in form and enter your email address. If there is an account with it, you get a mail with a link that works once, for one hour; choose a new password there. That signs you out on all devices and disconnects [connected apps](#connect-claude); your passkeys stay. The page says the same thing for every address, so check the spelling and the spam folder if nothing comes. After three mails in an hour no more are sent, but the links you have still work.
- If your server sends no mail, the page says so: ask the person who runs it for a reset link.
- Sessions stay signed in on your device for a while, and you can look at your photos all that time. The **Admin** pages and some actions, such as inviting a new person, ask you to sign in again if your last sign-in was more than 12 hours ago, and then bring you back to where you were.

### Installing the app

OpenPhotos can sit on your home screen or in your dock and open in a window of its own. **Account > Install the app** shows the way for the device you are on:

- **Android, and Chrome or Edge on a computer:** click **Install OpenPhotos**. If there is no button, look in the browser's menu for **Install app** or **Add to Home screen**.
- **iPhone and iPad:** in Safari, tap **Share**, then **Add to Home Screen**, then **Add**. The app keeps its own sign-in, so sign in once more when you first open it.
- **Safari on a Mac:** **File > Add to Dock**.

The installed app is the same app as in the browser and updates with your server; there is nothing to update yourself. It needs a connection: without one it says that you are offline and comes back by itself. No photos are stored on the device for offline use.

### Light and dark

OpenPhotos uses your device's theme and follows it when it changes. To choose yourself, open **Account > Appearance** and pick **Light** or **Dark**; **Same as this device** goes back. The choice is kept in that browser, so each device can have its own. Your photos look the same in both.

## 4. Uploading photos

**To upload:**

- Click **Upload** in the top bar, then choose **Files** or **Folder**, or
- Drag files or folders anywhere onto the window.

**What happens next:**

- A panel shows each file's progress, speed and time left. Three files upload at a time, in chunks.
- Files already in your library are recognised and skipped, so uploading the same card twice is safe. **Already in your library** means that a photo with exactly the same content is there, even if it has another name: the list then says **Same as** and that name, and a click opens the photo. Exact copies among the files you choose are kept once too, so your library can show fewer photos than the number of files you chose; the numbers at the end of the upload say how many.
- Uploading a file that is in your Trash brings it back into your library.
- Each new photo appears in your library at once with a **Processing…** tile. Within moments it gets its thumbnail, date and camera details. Videos also get a playable version.
- You can pause, resume, cancel or retry any file, or all of them.

**Large DSLR and RAW files** are fully supported. A RAW photo shot with a JPEG at the same time shows as one photo with a **RAW** badge, and both files are kept.

**If your connection drops,** uploads pause and continue on their own when it comes back.

**If you close or reload the tab,** the panel remembers what was interrupted. Choose the same files again and only the parts still missing are sent.

**Very large videos** (many gigabytes) upload like any other file, and photos you add at the same time do not wait for them.

- Keep the tab open and the computer awake until the panel says the video is done. It can take hours: 10 GB at 20 Mbit/s is a bit over one.
- If the tab closes anyway, open OpenPhotos again and choose the same file. It goes on where it stopped.
- If the panel says the browser sees an empty file, or cannot read it, the video is probably on a phone, a camera or a memory card, only in the cloud (OneDrive, iCloud), or still being copied. Copy it to a folder on your computer first and upload it from there.
- Every video is stored in full and can be downloaded, whatever its size. One that is too large for the server to open has no picture or converted version; it plays only if your browser can play the original.

On iPhone and iPad, keep the screen on and the browser in front while uploading. iOS stops uploads when the screen locks. Uploads go on when you come back; if Safari reloaded the page meanwhile, choose the same files again. The photo picker hands over only the still picture of a Live Photo.

**To upload straight into an album,** open the album and click **Upload to this album**, or drop files onto the album page. See [Albums](#7-albums).

## 5. Browsing and viewing

- **Photos** shows your whole library, newest first. Thumbnails load as you scroll, so even very large libraries stay quick and light on data.
- **Search:** press `/` or Ctrl+K (⌘K on a Mac) and type part of a file name or an album name. If your server can look at what is in photos, describe what you are after ("dog on a beach") and press Enter, or just stop typing: see [Searching by description](#searching-by-description).
- **Filter:** the buttons above your photos (**Date**, **Type**, **Camera**, **Lens**, **Place**, **Location**, **Orientation**, **File type**, **Album**, and **Added by** in shared albums) each list what you can choose, with how many photos each choice gives.
  - Choices in one filter widen it (Video or RAW); different filters narrow each other (Video, and 2024).
  - **Date** opens years and their months, a range from one day to another, and **On this day**.
  - **Place** lists countries; open one for its regions and cities, or type to find a place. Choosing a country or region takes everything in it. **No location** and your own places are there too.
  - What is on shows as chips below the buttons. Click a chip's cross to remove it, or **Clear all**.
  - On a phone, one **Filters** button opens them all, with the sort order.
- **Sort** by date taken, date uploaded, name or size. By name or size, photos are one run without date headings.
- **Keep or share a view:** the filters and the order are in the page's address, so you can bookmark it, reload it or go back to it. Someone else opening the link sees their own photos, not yours.
- **Views:** next to **Sort**, choose **Timeline**, **List**, **Bento** or **Map** (on a phone, the **View** button). The filters, the order and what you selected stay, and the photo at the top stays in view. Each kind of page (Photos, Favorites, albums, shared albums) remembers your last choice in this browser, and the view is in the address too.
  - **List** is a table: name, date taken, type, size, dimensions, length, camera and, in shared albums, who added each photo. Click **Name**, **Date taken**, **Size** or **Uploaded** to sort, and again to reverse. **Columns** shows or hides columns and switches to compact rows; drag a column's edge to resize it. Click a camera to show only its photos. On a phone each photo takes two lines.
  - **Bento** is a mosaic of small and large tiles, month by month. Favorites and some videos and others are shown large; tiles crop photos to fit (panoramas wider than 3:1 are shown whole). The same photos are always arranged the same way at the same window width.
  - Everything works from the [keyboard](#keyboard) too. On a list column header, Enter sorts and Alt with the left or right arrow resizes.
- **Favorites:** click the heart on a photo to add it. The **Favorites** page lists them.
- **Open a photo** by clicking it, or by pressing Enter on a focused photo.
  - Use the arrow keys to move between photos, and Escape to close. `s` favorites, `a` adds to an album, Shift+S shares, `d` downloads and `i` shows the info.
  - Videos play in the viewer.
  - A photo still processing says so. One that failed shows the reason and a **Retry** button.
- **Map** shows the photos that carry a location. Click a numbered circle to zoom in and a picture to open it; the photos in the area you are looking at are listed beside the map. With the map focused, the arrow keys move it and `+` and `-` zoom. The search and the filters work here too. A link above the map opens the photos without a location (the **Location** filter). An album's **Map** button shows that album only. The map comes from your own server. In a shared album it shows the photos you added, and other people's if they include the location.
- **Places** lists where your photos were taken: how many have no location first, then your own places, then each country with its regions and cities, with the dates and the number of photos. Sort by most photos, name or most recent, or type to find a place. On a phone, open it from the **Places** link on the map.
  - **Open a place** for its photos, with the usual views and filters, a small map, your visits (click one to see only those days) and the places in it or near it. In the viewer, the info panel (press `i`) names the place of a photo and links to it.
  - **Rename** gives a place a name of your own, such as "Grandma's town". Only you see it, and you can go back to the original name.
  - **New place** adds a spot of your own, such as home: give it a name, find it by name, with a pin on the map or by its coordinates, and set a radius. Every photo taken within the radius belongs to it. Deleting it leaves the photos and their locations as they are.
  - Places come from the location your camera or phone saved in the photo, or from the one you set yourself (see below). They are looked up on your own server, and your own photos are counted here, with everyone's if your server has a [shared library](#shared-library). People you share an album with see where a photo was taken only if you include the location ([section 8](#8-sharing-an-album)), and never the names or places you made yourself.
- **Set location** says where a photo was taken when the camera did not, or corrects it. Open the info panel (press `i`) and click **Set location**, or select photos and choose it in the bar; `l` does the same.
  - Pick a suggestion under **Same as…** (where your own photos from within two hours were taken), search for a place, click the map to put the pin there, or enter coordinates.
  - **Remove location** takes it away, and **Reset to original** brings back what the file says. Your files are never changed, so the originals you download keep the location the camera saved in them. People you share an album with never get that one for a photo you changed: where you include the location they see the one you set, and the files they download come without any.
  - Photos without a location: open **No location** in **Places**, or the link above the map. They are grouped by day. If your other photos of a day were all taken around one place, that day has a button such as **Use Palolem**, which sets it for all of them at once, with **Undo**. OpenPhotos never sets a location by itself.
- **Live updates:** photos uploaded from your phone, or by people adding to a shared album, appear without reloading the page.

### Searching by description

Your server looks at your photos, so you can find them by what is in them. This is on by default. It runs on your own server, and no photo is sent to anybody.

- **Type what you see**, such as "birthday cake" or "red car in the snow", and press Enter or wait a moment. While you type, file names and your own tags match at once.
- The results come best first. Under **Weaker matches** are photos that may fit less well. The filters still work; their counts are for all your photos, not for the results.
- **Names and dates work too:** "Anna at the beach last summer" finds photos of Anna, from last summer, at the beach. While you type, a panel under the search box shows what will become a filter; press Enter to use it.
  - It knows the people you named, your albums, your tags (write "tagged garden"), the places in your library, and dates such as "2024", "December 2025", "yesterday" or "last summer". Also "videos", "photos", "screenshots" and "favorites".
  - The filters appear above the photos. Click **×** to remove one, or **as text** if the words meant something else, such as the city Paris and not a person.
  - If two people have the same first name, choose the one you mean in the panel.
  - This also works with smart search or people turned off; the rest of the text then matches file names.
- **More like this:** open a photo and click **More like this** (on a phone it is in the info panel) to see photos that look like it. The browser's Back button returns to the photo.
- **After you upload**, or when the feature is new on your server, it needs time. A line above the results says how far it is: "Still looking at your photos: 180 of 262." The others are found by name until then.
- Smart albums and the map match names only.
- To turn it off, or to delete what it stored, see [Smart search and people](#smart-search-and-people).

### Text in photos

Your server can read the words on signs, in screenshots and on documents, so that "invoice 4711" finds the photo of the invoice. **This is off until the owner of the server turns it on**, in [Account](#smart-search-and-people).

- **Search for a word** as usual. Photos with it are listed under **Text in photo**, after those whose name matches. Capitals and accents do not matter, and the beginning of a word is enough: "inv" finds "Invoice". If you type several words, all of them must be in the photo.
- **Copy the text:** open the photo and the info panel (press `i`), and click **Copy text**.
- **Only you** find and see the text in your photos. Somebody you share an album with does not, also not by searching in the album.
- It reads European languages in Latin letters, Greek, Chinese and Japanese. It does not read videos, handwriting only sometimes, and very long scrolling screenshots badly.
- What it reads can be private, such as an account number. It is stored encrypted and is not in the backups. It is only in an [export](#exporting-your-library) if you ask for it.

### People

Your server groups your photos by the people in them. This is on by default and experimental: it makes mistakes, and you can put them right. Only you see your people and their names; somebody you share an album with never does.

- **Open People** from the sidebar. On a phone it is a button on the **Albums** page. A person appears once they are in three photos or more; until you name them they are "Unnamed".
- **Name a person** with **Add name**, or on their page. If you already have somebody by that name, you are asked whether they are the same person. Children often end up in several groups as they grow: merge them.
- **Merge:** click **Select**, choose two or more people and click **Merge** (or press `m`). **Undo** is offered for a short while.
- **Suggestions** asks one question at a time, such as "Is this Mina?". Answer with the buttons, or with `y`, `n` and the right arrow to skip.
- **A person's page** has all their photos, with the usual views and filters. **Hide** takes them out of the lists and filters (you find them under **Hidden**). **Remove** forgets the name and the group; the photos stay.
- **Review faces**, on a person's page, shows the faces that were found. Select the wrong ones and **Move to…** somebody else, or say **Not this person** or **Not a face**. **Use as picture** chooses the picture of the person.
- **In the viewer**, the info panel (press `i`) lists who is in the photo. **Show faces** draws a box around each face; click one to open the person.
- **Filter by people:** the **People** filter shows photos with **Any of** the people you choose, or only those with them **All together**. A smart album can keep it. The map does not have this filter.
- To turn it off, or to delete what it stored, see [Smart search and people](#smart-search-and-people).

### Tags

Tags are your own words for your photos, such as "Garden" or "To print". A photo can have as many as you like. Only you see your tags; somebody you share an album with never does.

- **One photo:** open it and look at **Tags** in the info panel (press `i`). Type into **Add a tag** and choose one of your tags from the list, or press Enter for a new one. The cross takes a tag off, and a click on a tag shows all photos that have it.
- **Several photos:** select them and click **Tags** in the bar. A tick means that all of them have the tag, a dash that some do. Tick a tag to put it on all of them, untick it to take it off all of them, and click **Save**.
- **Find photos by tag:** the **Tags** filter shows photos with **Any of them** or only those with **All of them**. A smart album can keep it. The map does not have this filter. Typing a tag's name in the search box finds its photos too, among others that match; "tagged garden" shows only those.
- **The Tags page**, in the sidebar (on a phone, a button on the **Albums** page), lists all your tags with the number of photos. **Rename** a tag there, or **Delete** it, which takes it off its photos and leaves the photos alone. To merge two tags, give one the name of the other: you are asked first.
- "beach" and "Beach" are the same tag.

#### Suggested tags

With [smart search](#smart-search-and-people) on, OpenPhotos suggests tags for your own photos, such as "Snow" or "Dog". A suggestion is not a tag: nothing gets one until you say so.

- **One photo:** under **Tags** in the info panel there are up to five suggestions with a dashed outline. Click one to add it, or its cross to say no.
- **Many photos:** the Tags page lists **Suggested** words with the number of photos. Open one, untick the photos that don't fit, and click **Add tag**. It shows up to 100 photos at a time; the next ones come after these.
- **No** is remembered: that word is not suggested for that photo again. The same goes for a photo that you take the tag off.
- **Don't suggest** on the Tags page switches a word off for all your photos. It is then under **words you switched off**, where you can switch it on again.
- If you have a tag for the word already, that one is used, also after you renamed it.
- The words are things, scenes and activities, never anything about a person. There are 134 of them, in English. About 9 of 10 suggestions were right on public photos, so look before you click. Many photos get no suggestion.

## 6. Selecting photos

| To | Do this |
|---|---|
| Select one photo | Click its checkbox, or long-press it on a touch screen |
| Select a range | Select one (or move to it with the keyboard), then Shift-click another |
| Select everything that matches | Ctrl+A (⌘A on a Mac). Above 1,000 photos it first asks, with the number |
| Clear the selection | Escape |
| Use the keyboard | Arrow keys move, Space or X selects, Shift+arrow extends, Enter opens |

In **Year** grouping on a touch screen the squares have no checkbox to tap: long-press to select, then tap others.

While photos are selected, a bar at the top shows how many and offers:

- **Favorite** or **Unfavorite**.
- **Add to album**: choose an album or **New album…**.
- **Set location**: say where they were taken.
- **Tags**: put tags on them or take tags off. See [Tags](#tags).
- **Download**: one file, or a single ZIP for several.
- **Export**: your own photos with their dates, places, favorites and tags in files next to them. See [Exporting your library](#exporting-your-library).
- **Move to Trash**, with **Undo** for a few seconds afterwards.
- Inside an album: **Remove from album** and **Use as album cover**. In **Album order**, also **Move**.

### Keyboard

Press `?` (or Tab once from the top of a page and choose **Show keyboard shortcuts**) for the full list for your computer. The most used:

| Keys | What they do |
|---|---|
| Arrows, Home, End, Page Up, Page Down | Move in the grid; Ctrl+Home and Ctrl+End go to the first and last photo; Alt with up or down jumps a day or month |
| F6, Shift+F6 | Move between the top bar, the filters, the selection bar and the photos |
| `/` or Ctrl+K, `f` | Search; open the filters |
| `g` then `p`, `a`, `m`, `l` | Go to Photos, Albums, Map, Places |
| `g` then `d` | Jump to a date |
| `v` then `t`, `l`, `b` | Timeline, List, Bento |
| `1`, `2`, `3` | Group by day, month, year |
| `s`, `a`, `l`, `i` | Favorite; add to album; set location; open with the info panel |
| Delete or Backspace | Move to Trash (it asks first); Ctrl+Z undoes |
| `u` | Upload |

These act on the selection, or on the focused photo when nothing is selected. Keys pressed on their own (letters, numbers, punctuation) do nothing while you type in a field, and you can turn them off in the shortcut list or on **Account**. The setting is kept on each device.

## 7. Albums

- **Create:** go to **Albums** and click **New album**, or select photos and choose **Add to album → New album…**.
- **Add photos:**
  - Open the album and click **Add photos** to pick from your library, or
  - Click **Upload to this album** to upload new files straight into it, or
  - On a computer, drag photos from any grid onto the album's name under **Albums** in the sidebar. Drag one of the selected photos to add them all. Without a mouse, use **Add to album** in the selection bar or the viewer. Both also work for albums shared with you where you can add photos.
- **Find an album's photos among all of yours:** the **Album** filter narrows Photos or Favorites to one or more albums, shared ones included. It combines with the other filters.
- **Cover:** the newest photo, unless you open a photo in the album and choose **Use as album cover**. If that photo leaves the album or goes to the trash, the newest one is shown again.
- **Arrange the photos:** open the album and choose **Sort → Album order**. Then drag photos to where you want them, or select them and click **Move** (to the start, earlier, later, to the end). From the keyboard, Ctrl or ⌘ with Shift and an arrow moves the focused photo (or the selection) one step, and with Home or End to the start or end.
  - Everyone who opens the album can choose **Album order** and sees the same arrangement; the viewer's previous and next follow it.
  - The owner of an album and people who **can add photos** may arrange it. People who **can view** cannot.
  - New photos go to the end. A RAW+JPEG pair moves as one. If two people arrange at the same time, both moves are kept, one after the other.
  - Clear the filters and the search before moving photos.
- **Rename** or **Delete** from the album page. Deleting an album never deletes photos; they stay in your library, and in the libraries of anyone who added to it.
- A photo can be in as many albums as you like.

### Smart albums

A smart album is a filter with a name, such as "Videos from 2024" or "RAW files from the big camera". Photos that match show up in it on their own, new uploads too.

1. In **Photos** or **Favorites**, choose filters, search text and a sort order.
2. Click **Save as smart album**, next to the active filters, and give it a name.

It is listed on the **Albums** page, under your albums. On its page you can change the filters: that changes only what you see, until you click **Save changes**. **Undo changes** goes back to the saved filters.

- Only you can see it, and it cannot be shared, because every new photo that matches would be shared too. To share the photos, select them and choose **Add to album**.
- You cannot add or remove single photos. A photo leaves when it no longer matches.
- Deleting a smart album never deletes photos.
- If it uses an album that was deleted or is no longer shared with you, its page says so and can show the photos without that album.
- Smart albums are not part of an export.

## 8. Sharing an album

You share **whole albums**, with people, **by email address**. Everyone needs an account to see anything; there are no public links.

**To share:**

1. Open the album and click **Share**.
2. Enter the person's email address.
3. Choose what they can do:
   - **Can view**: see the photos and download them. This is the default.
   - **Can add photos**: also upload into the album, add their own photos and arrange the album's order. Choose this for colleagues, family or anyone who was at the event.
4. Click **Share**.

**What the other person gets:**

- **If they already have an account** on your server, the album appears under **Shared with me** right away.
- **If they don't have an account yet,** OpenPhotos creates a sign-up link.
  - It only lets them create an account with that exact email address, and it expires after 7 days by default.
  - If your server has email set up, they get it by email. Otherwise click **Copy link** and send it to them yourself.
  - Once they sign up and sign in, the album is waiting under **Shared with me**.

**Managing access:**

- The **Share** dialog lists everyone with access, their role, and whether an invite is still pending.
- Change someone's role at any time.
- **Remove** takes away their access immediately. Files they already downloaded stay with them.
- Need to resend a pending invite? **Copy link again** creates a fresh link and retires the old one.
- The album header shows the initials of the people it is shared with.

**What shared people can and cannot see:**

- Sharing shows them this album, never the rest of your library. (People who see all photos of a [shared library](#shared-library) see them anyway.)
- They don't get to know where your photos were taken, unless you say so (below) or they see it in the shared library.
- They never see your tags or the names of the people in your photos.
- Photos added by someone with **Can add photos** stay in their own library and count towards their storage. If you remove them, their photos leave your album but stay in their library.

**Where your photos were taken:**

- **Include location** in the **Share** dialog is off for everyone until you turn it on, for a new person or for someone already in the list.
- **Off:** they see the date and the camera, but no location: not in the photo's info, not on the map and not in the **Location** filter. The location is also removed from the files they download. Your own files are never changed, and the picture itself is exactly the same.
- **On:** they see where each of your photos was taken, on the album's **Map** too, and the files they download keep the location. Names you gave to places are never shown to them.
- For a few file types the location can't be removed safely (some older RAW and video formats, or damaged files). The dialog says how many of your files that concerns. People can't download those, unless you turn on **Allow those downloads anyway, location included**.
- This covers only your own photos. Everyone who adds photos to the album decides about theirs, with **Location of your photos** on the album's page. That choice counts for everyone in the album, you included.
- The time zone of a photo's date stays visible. A caption or keyword that names a place is not removed.
- Turning it off later doesn't change files people already downloaded.

## 9. Albums shared with you

- **Shared with me** in the sidebar (or the tab bar on a phone) lists albums other people shared with you, with the owner's name and your role.
- **With "Can view":** open the album, browse, view and download.
- **With "Can add photos":** you can also:
  - click **Upload to this album**, or drop files onto the album page, to upload new photos straight into it;
  - click **Add photos** to add photos already in your library.

  Everyone with access sees new photos appear live. Uploads keep going if you leave the page, and resume after a reload.
- **Location of your photos** (when you can add photos) decides whether the others in the album see where the photos you added were taken. It is off until you turn it on.
- **Leave album** removes it from your list. You can only get it back if the owner shares it again.

## 10. Downloading

- **One photo:** open it and click **Download original**. You get the exact file you uploaded, byte for byte. For a RAW+JPEG pair, choose **Download JPEG** or **Download RAW**.
- **Into the Photos app (iPhone and iPad):** open it, tap **Share**, then **Save Image** or **Save Video**. **Download original** saves to the Files app instead. For a large file the app asks you to tap **Save or share** once it has the file.
- **Several photos:** select them and click **Download**. They arrive as one ZIP.
- **A whole album:** open it and click **Download album**. This works for albums shared with you too.
- **Other people's photos** come without the location, unless they included it. If a file is refused or missing from the ZIP, its location can't be removed; the person who added it can allow it.

ZIPs stream straight to your browser's downloads, so even albums of many gigabytes work. Files inside are the untouched originals, and RAW+JPEG pairs include both files. A single ZIP holds up to 10,000 files by default.

### Exporting your library

An export is a complete copy to keep or to take somewhere else: your files exactly as you uploaded them and, next to each one, two small files (JSON and XMP) with its date, place, favorite, tags and camera, including your corrections. There is also a file per album with its name, cover and photos in order.

1. Go to **Account → Export everything**. For less, open an album and click **Export**, or select photos and click **Export**.
2. Check what is included and how big it is, and choose the **size of each part**. Large libraries are split into several ZIP files. Each works on its own. With 1 GB, a part takes about 7 minutes at 20 Mbit/s; bigger parts are more likely to break off.
3. In Chrome and Edge on a computer, click **Choose a folder and start**. OpenPhotos saves the parts there one after another, checks that each is complete, and tries again when the connection drops. In other browsers, click **Start downloading**; the parts go to your browser's downloads.
4. Keep the tab open. The list shows which parts are done, which failed and why, and you can download any part again without the others, also after a reload.

**Names of people.** Tick **Include the names of people** to have the names of the people in each photo written into its two files, where other photo programs can read them. It is off unless you tick it, and only there while People is on. Only people you have named are written, and nobody you have hidden. That includes photos the server put with a person by itself, so a mistake you have not corrected is written too. Where the faces are, their pictures, and what the server uses to compare them are never in an export. Importing an export does not bring people back: the names stay in the files, and the server looks for faces anew.

**Text in photos.** Where your server reads it, tick **Include the text in photos** to have it written into the JSON file of each photo. It is off unless you tick it. The export is not encrypted, so think of what is on your documents.

If one photo's file is damaged in your storage, its part says which one. You can leave that photo out and download the rest.

**Not included:** photos that belong to other people (they can export their own), the Trash, names you gave to places, and who your albums are shared with.

**The export is not encrypted** and says where and when your photos were taken. Keep it somewhere safe.

### Importing an export or a folder

This brings an OpenPhotos export back, here or on another server. It also takes a folder of photos with XMP files from another program. The keywords in those files become tags; keywords inside the photos themselves are not read.

1. Go to **Account → Import an export or a folder**.
2. Click **Choose ZIP files** and select the parts of your export, all at once or a few at a time. If you unpacked them, or have a plain folder, click **Choose a folder**.
3. Check what was found. OpenPhotos says if a part is missing, or if a ZIP file is damaged.
4. Click **Start the import** and keep the tab open.

Your photos come back with your favorites, tags, corrected dates and places, and your albums with their order and cover. Photos that are already in your library are not uploaded again, and photos that are in your Trash come out of it. Dates, places, album names and orders you have changed since the export stay as they are now.

If the import is interrupted, choose the same files again: it goes on where it stopped. Who your albums were shared with is not in an export, so share them again if you need to.

## 11. Trash

- **Move to Trash** from the selection bar or the viewer. **Undo** brings photos back straight away.
- The **Trash** page lists trashed photos with how many days are left before they are deleted for good (30 days by default).
- **Restore** puts photos back exactly where they were, albums included.
- **Delete forever** or **Empty trash** removes photos permanently from the server and your bucket. This cannot be undone, and the app asks you to confirm.
- Trashed photos disappear from albums and from everyone you shared them with.

### Similar photos

**Similar photos** in the sidebar (on a phone: **Account → Review similar photos**) shows groups of your own photos that look alike. There are two kinds:

- **Nearly identical**: copies of the same picture, also in other sizes, and shots with hardly a difference. One photo is marked **Suggested**: a favorite, or else the one with the most detail. It is only a suggestion. OpenPhotos does not look at faces or closed eyes.
- **Similar shots**: photos of the same scene, each taken at most two minutes after the one before. They need smart search. Nothing is suggested here, because only you can see which one is best. Now and then a photo of something else is among them.

1. Click a photo to compare two side by side. The arrow keys, **Next** or the small pictures below go through the group. When you find a better one, choose **Compare with this one**: it stays, and you go on with the rest.
2. **Zoom in**, a double-click or the mouse wheel enlarges the same spot of both, and dragging one moves both. Large photos are shown in full resolution, so you can compare how sharp they are.
3. Tick **Keep** on every photo you want to keep.
4. Click **Keep 1, move 4 to Trash** and confirm. **Undo** brings them back, and so does the Trash.

**Keep all** leaves every photo where it is and hides the group until another similar photo is added. A RAW+JPEG pair counts as one photo, and both files go to the Trash together. Videos are not compared.

Nothing is ever removed without your confirmation.

## 12. Storage used

- **Account → Storage** shows how much space your library uses:
  - originals;
  - previews and thumbnails;
  - trash;
  - photo and video counts.
- The sidebar shows a short **N used** line.
- The owner also sees a **Whole server** total under **Storage** in the admin area.

Space used in the trash is only freed after the trash is emptied or the items expire.

## 13. Inviting people to the server

Owners and admins can add people from **Users** in the admin area.

1. Under **Invite someone**, choose a role and click **Create invite link**. Admins can invite members; only the owner can invite admins.
2. Send the link to the person. It works once, for 7 days by default.
3. They open it, choose a password or passkey, and confirm that they understand the person who runs the server can access their photos. Then they sign in to a library of their own. The page also says whose photos they will see.

Roles:

- **Owner**: everything, including server settings, storage and keys.
- **Admin**: invite members and manage users.
- **Member**: their own library, plus what is shared with them.

### Shared library

Usually everybody sees only their own photos and the albums shared with them. The owner can change that under **Users**, **Shared library**: then everyone with access to all photos sees and can download everyone else's photos and videos, originals included, those added before and those added later.

- **How you invite somebody decides what they see.** An invite made under **Users** gives access to all photos. Somebody you only shared an album with sees just that album, and nobody sees their other photos.
- **People who were here before** are listed when the owner switches it on, each with **All photos** or **Only shared albums**. Nobody gets more than the owner chooses there. The owner can change it for each person later, in the list of people. Whoever sees all photos is also seen by the others. The owner and admins always see all photos.
- **Where photos were taken** is a switch of its own and off at first. Switched on, everyone with access to all photos sees the places on the map, and downloaded files keep them. This can show home addresses. Switched off, the location is removed from the files, and the few files it can't be removed from can't be downloaded.
- **Everyone is told** the next time they open OpenPhotos, and again when places are switched on. The page of an invite says it before the account is made.
- **Your photos stay yours.** Nobody else can change, delete or restore them, or put them in an album. When you select photos and some are other people's, a line says so, and only your own are changed.
- **Private in any case:** the trash, your favorites, tags, the names of people, your names for places, smart albums, the text in your photos, and how much space you use. Photos the server could not process are not shown either.
- The **Added by** filter shows one person's photos.
- **Switching it off** ends it at once, and albums stay shared. Files that people have downloaded stay with them.
- **Connected apps** such as Claude see what you see, so everyone's photos too. They change only yours.

**Somebody forgot their password?** If the server sends mail, they can help themselves with **Forgot password?** on the sign-in page. Otherwise the owner makes a reset link for them under **Users** and sends it to them; it works once, for 24 hours.

**For the owner: Email.** On the same page, **Email** says whether the server is set up to send mail. **Send a test mail** sends one to your own address and tells you whether the mail server took it, or what to change. Set mail up before you need it: without it, nobody can make a reset link for you. [How to set up mail](./self-hosting.md#email).

Usually you don't need this step at all: sharing an album with a new email address sends them an invite automatically.

## 14. Your account

On **Account** you can:

- Change your name.
- Change your password. This signs you out everywhere else and disconnects [connected apps](#connect-claude).
- **Add a passkey** to sign in with Face ID, Touch ID, Windows Hello or a security key, with no password to type. You can rename or remove passkeys later.
- See **Where you are signed in**, and sign out any device, or all other devices. That does not disconnect [connected apps](#connect-claude).
- See your storage use.
- See what your server does to find photos by description or by the text in them and to group people, and turn it on or off: see [Smart search and people](#smart-search-and-people).
- Connect Claude to your photos, and disconnect it: see [Connect Claude](#connect-claude).
- Choose [light or dark](#light-and-dark).
- **Export everything**: see [Exporting your library](#exporting-your-library).
- **Import an export or a folder**: see [Importing an export or a folder](#importing-an-export-or-a-folder).
- Turn single-key [keyboard shortcuts](#keyboard) off, and see the list.
- Bring over photos from the old browser-only version, under **Photos on this device**, if this browser still has them.

**For the owner: Keys.** **Account > Administration > Keys** shows which master key the server uses. Every six months it asks you to type two groups of your recovery kit, to be sure you still have it. There you can also **rotate the master key**: you get a new kit, and the old one stops working once you finish. Do that if a copy of the kit is missing or someone may have seen it. No photo is uploaded again. On Cloudflare you change the secret yourself, and the page says when: see [Replace the master key](./deploy-cloudflare.md#24-replace-the-master-key).

### Smart search and people

Search by description and people are on by default; [text in photos](#text-in-photos) is off. The first time you open OpenPhotos with them, a notice says what they do. The people part is experimental: it stores a numeric description of each face, which is biometric data, and in some places you need the consent of the people in your photos.

Under **Account > Smart search and people**:

- **People in my photos** turns people on or off for your own photos. Everyone can do this for themselves.
- **For the owner:** **Search by description**, **Text in photos** and **People, for everybody on this server** are switches for the whole server. The owner also sees what the work has cost so far, where the server knows its price, and can **Pause** and **Resume** it. If the rest would cost more than about a dollar, the server stops and waits until the owner clicks **Continue** or **Turn off**. If it then turns out to cost much more than it said, it asks once more.
- **Turning a feature off** gives you two choices. **Turn off and delete** removes everything it stored and says how much that was. **Turn off, keep the data** stops the work; what is stored stays on the server, unused and shown nowhere.
- **Delete what is stored** does the same later. No photo is ever deleted by this.
- [Suggested tags](#suggested-tags) come from the search by description and go with it. Tags you have added stay, and so do your answers.

Deleting people cannot reach everything: the daily and weekly backups keep names and where the faces are (never the numeric descriptions) until newer backups replace them; a storage bucket with versioning keeps deleted face pictures until its own rules remove them; and backups made outside OpenPhotos are up to whoever runs the server.

### Connect Claude

You can connect Claude to your photos and ask for them in your own words: "find the beach at sunset last summer". Under **Account > Connected apps** is the address to use; it ends in `/mcp`.

- **Claude on the web or in the app:** open the connectors in the settings, add a custom connector and paste the address.
- **Claude Code:** run `claude mcp add --transport http openphotos https://<your domain>/mcp`. Then start Claude Code, enter `/mcp` and choose openphotos to sign in.

Claude then opens a page of your server. Sign in, read who asks and choose what it may do:

- **Look** is ticked: it finds and shows your photos.
- **Organise** is not: tick it if Claude should also make albums, put photos into albums and take them out, and set favorites and tags.

Then click **Connect**. Only do that if you have just started it yourself.

- Claude sees what you see, also albums others share with you, and the text that was read in your photos. It can't delete photos, share albums or upload, whatever you tick.
- **Pictures and frames it looks at are sent to Anthropic**, the company behind Claude.
- It can look into videos: "when does she blow out the candles?" It sees single frames, without the sound. Ask for a clip of up to a minute, and say so if you want it in the original quality; else you get a small one. A clip begins a little before the moment you name. Your video stays as it is.
- When you ask for a file or a clip, it gives you a link that works for ten minutes. Whoever has the link has the file.
- With **Organise** you can say "make an album of the best photos from Lisbon" or "tag these with garden". Claude says what it changed, up to 200 photos at a time, and you can undo all of it: take photos out, delete the album or the tag, or ask Claude to take it back. It changes your own photos only.
- **Albums you share:** whoever sees the album also sees a photo that is put into it. OpenPhotos refuses such a change until Claude says that you know. Read what Claude asks before you say yes.
- **To allow more or less later**, click **Disconnect** under **Account > Connected apps**, connect again in Claude, and tick what you want.
- To end it, click **Disconnect** under **Account > Connected apps**. It works at once. A new password ends it too, and so do 60 days without use.
- **For the owner:** the switch **Connected apps on this server** turns it off for everybody.

## 15. Troubleshooting

| Problem | What to do |
|---|---|
| A photo stays on **Processing…** | Wait a minute; large RAW and video files take longer. If it shows a failure, click **Retry**. If many photos are stuck, ask the owner to check the worker's logs (`docker compose logs worker`). |
| A video says it is being prepared | The playable version is still being made. Long or 4K videos take a few minutes. |
| "Sign in again to continue" when sharing | Inviting a new person needs a recent sign-in. Sign in again and the share continues. |
| An invite link says it has expired | Ask the person who invited you to share again or send a new invite. Links last 7 days by default. |
| I asked for a new password and no mail came | Look in the spam folder, and check that you typed the address of your account. Then ask the owner, who can test the mail settings or make a link for you. |
| I got a mail about a new password and did not ask for one | Somebody typed your address on the sign-in page. Ignore the mail: nothing has changed. |
| Someone can't see an album I shared | Check the email address in the **Share** dialog. A pending badge means they haven't created their account yet; use **Copy link again** to send a fresh link. |
| The browser asks to allow multiple downloads | Allow it, or download several photos as a ZIP using **Download** on a selection. |
| A file is listed as "not being uploaded" | The upload panel names each such file and says why. Files a camera writes next to its videos (XML, THM, LRF, SRT) are not needed. For a video with 0 bytes, see [Uploading photos](#4-uploading-photos). |
| "Cannot reach your server" says no server was found | The address answers, but not with OpenPhotos. Try again in a few minutes; if it stays, tell the owner. Your photos on the server are not affected. |
| "You're offline" | The device has no connection, or your server cannot be reached. The page comes back by itself once it can be. |
| Uploads stopped on my iPhone | iOS stops uploads when the screen locks. Reopen the page, select the same files again, and only the missing parts are sent. |
| I lost my recovery kit | As long as the server still runs, everything keeps working. As the owner, open **Account > Keys** and rotate the master key now: that gives you a new kit. If the server's key is lost as well, photos cannot be decrypted. |

## 16. Privacy: what to know

- **Encryption.** Your photos are encrypted in the bucket, so the storage provider cannot read them.
- **The server can read them.** The server holds the keys, so whoever runs the server can technically access every library on it. Only use a server run by someone you trust.
- **Looking at your photos.** To find photos by description and to group people, the server looks at the photos itself; no photo is sent to anybody. Both are on by default. Reading the text in photos is off until the owner turns it on. How to turn them off and delete what they stored: [Smart search and people](#smart-search-and-people).
- **No outside services.** The app makes no requests to outside services: no analytics, no ad trackers, no third-party fonts.
- **Claude.** If you connect it, the pictures it looks at go to Anthropic. Nothing is sent as long as you connect nothing: see [Connect Claude](#connect-claude).
- **Sharing.** Shared albums are visible only to signed-in people you shared them with. Once someone downloads a file, it is theirs; removing their access does not take it back.

---

**Built at Autter.**
