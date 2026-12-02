# IPA uploads: 15 games in 4 manual parallel batches

The current upload workflow uses the existing personal Telegram Premium session
and sends documents to Saved Messages. The old five-game manifest remains for
legacy source diagnostics; it is not used by the new upload workflow.

- `batch_1`: Tears of the Kingdom, HunterX, SNIPER WARRIOR ELITE, Silver Axe.
- `batch_2`: The Rogue Prince of Persia, Critical Strike Shooter: SWAT Rescue Missions, Sacre Bleu, FPS Bullet Storm.
- `batch_3`: Hadean Tactics, Stolen Realm, Super Mario Galaxy 2.
- `batch_4`: Call of Duty and three PUBG MOBILE 4.7.0 variants, all four in parallel. PUBG files receive distinct numeric suffixes because the source names are identical.
- `single_sidekit`: only the newly supplied SideKit IPA, independent of the expired game manifest. Reads the real app name/version from the IPA and omits the Switch caption. Supports single-stream fallback when the source ignores HTTP Range.
- `single_alturath` (default): one signed Alturath IPA, provided as `source_url` at dispatch or the `ALTURATH_SOURCE_URL` repository secret (prefer the secret for confidentiality). It is not stored in Git. Auto-detects the app name/version and omits the Switch caption.
- `all_batches`: all 15 games, earliest signed URL expiry first.

Temporary signed source URLs are in `switch_uploader/temporary_urls.txt`, in
the listed order. No additional download secret is required. Since this is a
public temporary repository, these URLs are public until they expire; removing
the file in a later commit does not erase prior Git history. The existing
TG_API_ID, TG_API_HASH and TG_STRING_SESSION secrets are unchanged.

Select **Actions → Nintendo Switch IPA to Saved Messages → Run workflow**
and select a batch, or choose `all_batches` for all 15 games without
waiting between separate runs. No transfer starts automatically on push.
Use a single run at a time to avoid duplicate Telegram session usage.
Four downloads and four upload pipelines may run independently, with eight
HTTP Range connections and six Telegram upload parts in flight per file, using
one main Telegram connection. Dedicated experimental media connections were
removed after the live server reported mismatched MTProto session IDs.
When a download finishes, the next game can begin downloading while the
previous file uploads. The worker waits for disk capacity only if necessary;
message order follows transfer completion. A failed file does not stop siblings.
Final sends are serialized to avoid racing Telegram messages. Files retain the
existing filename convention without thumbnails. Switch files retain the existing caption; the fourth batch has no Switch-only caption.

The signed sources must support HTTP Range, fit the Telegram part limit, and
remain valid throughout the transfer. Do not retry a whole batch blindly:
successful files already sent to Saved Messages may be repeated.

---

## Previous five-game configuration (historical only)


**Solateria was previously delivered and is excluded from this manifest.**

The five configured games are sent sequentially as IPA documents to the
authorized personal Telegram Premium account's **Saved Messages**.

## Batch options (ONLY TWO)

`first_two`:
1. Ready or Nowhere — 1.0.0
2. Air Strike Command Tactical Assault Operation — 1.0.0

`last_three`:
3. Mario vs. Donkey Kong — 1.0.1
4. Cult of the Lamb — 1.5.27
5. Super Mario 3D World + Bowser's Fury — 1.2.2

Source URLs are the exact user-supplied links in `switch_uploader/games.json`.
The four previously configured icon URLs remain as metadata; Air Strike
has no icon URL because none was provided. **The uploader never downloads
an icon, sends a cover-photo message or sets a Telegram document thumbnail**.
It sends only each IPA document with the formatted name, in the order above.

Every IPA filename follows `Game Name - Version [ @iKiraPlus ].ipa`.
The Telegram caption remains:

```text
لعبة نينتندو سويتش حصرية.

- تتطلب آيفون 16 فما فوق.
- تتطلب إصدار ios26 فما فوق.
- قد تحتوي تحميل داخلي.
```

## Manual upload only

Go to **Actions -> Nintendo Switch IPA to Saved Messages -> Run workflow**,
then choose one of exactly two options: `first_two` or `last_three`.
`first_two` is the default. **No upload runs automatically on git push.**
The commit is marked `[skip ci]` so the source diagnostic is not triggered
by this update. Do not run two workflows concurrently with the same
Telegram StringSession.

The three repository secrets `TG_API_ID`, `TG_API_HASH`,
`TG_STRING_SESSION` must be configured for your personal Premium account.
Files are downloaded/uploaded sequentially and removed from local disk
between games. Ranged downloading and Telegram parts include retries.
A cancelled GitHub runner loses unfinished file progress, and transfer
speed depends on both the source server and Telegram.
