# Save an S3 key pair

Use the installed helper to save application or backup storage credentials outside Git. Create your private Host Kit settings directory first.

```sh
mkdir -p "$HOME/.config/ai-host-kit/places"
chmod 700 "$HOME/.config/ai-host-kit/places"
python3 /absolute/path/to/installed/setup-hosting/scripts/save_s3_key.py \
  --output "$HOME/.config/ai-host-kit/places/application-files.env"
```

Choose a different new filename for each application, backup writer or restore reader. The helper keeps an existing file in place and refuses to replace it.

Copy the access key from your provider, paste it at the first prompt and press Return. The terminal keeps the value hidden and prints `Hidden value received.` Copy and paste the secret key at the second prompt, then press Return. Paste one value at a time. Standard terminal bracketed pastes and CRLF line endings are accepted. Embedded control characters and incomplete paste markers are refused.

The final message confirms that the file was saved with owner-only permissions. It contains only `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`. The next storage check verifies whether the provider accepts the pair. Keep the provider's one-time secret dialog open until that check succeeds.
