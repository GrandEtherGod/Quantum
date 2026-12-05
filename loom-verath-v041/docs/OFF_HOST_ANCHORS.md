# Off-host anchors

Anchors bind the Chrono-Scribe ledger tip to a custody store kept off the
ledger host, such as a checkout of the `anchor-custody` repository. The
`anchor-verify` command reads anchors and trusted keys from custody, so a
rewritten ledger cannot also rewrite the evidence it is checked against.
The format and verdicts are described in `loom_verath/anchors.py`.

## Choose where the signing key lives

The `anchor-seal` and `anchor-pubkey` commands take a `--signer` option:

| `--signer` | Key location | `--kms-key` value |
| --- | --- | --- |
| `local` (default) | The runtime's own Ed25519 identity key on this host | not used |
| `aws-kms` | An Ed25519 key in AWS KMS | Key id, key ARN or alias, such as `alias/loom-anchors` |
| `gcp-kms` | An Ed25519 key version in Google Cloud KMS | Full `projects/.../cryptoKeyVersions/N` name |

With a KMS signer the private key never leaves the cloud service. The ledger
host can request signatures but cannot copy the key, and every signature is
logged by the provider. Each signature is checked against the key's public
key before an anchor is written. Azure Key Vault does not offer Ed25519 keys,
so it is not supported.

## Set up AWS KMS

Install the extra with `pip install 'loom-verath-runtime[aws]'`, then create
a signing key and an alias:

```sh
aws kms create-key --key-spec ECC_NIST_EDWARDS25519 --key-usage SIGN_VERIFY \
  --description "loom-verath anchor signer"
aws kms create-alias --alias-name alias/loom-anchors --target-key-id <KeyId from the output>
```

The ledger host needs only `kms:GetPublicKey` and `kms:Sign` on that key.
Credentials come from the standard AWS chain, and `--aws-region` picks the
region when it is not set there.

## Set up Google Cloud KMS

Install the extra with `pip install 'loom-verath-runtime[gcp]'`, then create
a key ring and an Ed25519 signing key:

```sh
gcloud kms keyrings create loom-anchors --location global
gcloud kms keys create anchors --keyring loom-anchors --location global \
  --purpose asymmetric-signing --default-algorithm ec-sign-ed25519
```

The key version name is
`projects/<project>/locations/global/keyRings/loom-anchors/cryptoKeys/anchors/cryptoKeyVersions/1`.
The ledger host needs the `roles/cloudkms.signerVerifier` role on that key,
and credentials come from Application Default Credentials.

## Trust the key, then seal

Print the public key and add it to custody in its own reviewed commit:

```sh
loom-verath anchor-pubkey --signer aws-kms --kms-key alias/loom-anchors
echo "<public_key_b64>" >> <custody>/<ledger-id>/trusted_keys.txt
```

Then seal and verify. `anchor-seal` refuses a signer whose key custody does
not already trust, except for `--bootstrap-trust` on the first seal of an
empty store.

```sh
loom-verath anchor-seal --custody <custody> --ledger-id <ledger-id> \
  --signer aws-kms --kms-key alias/loom-anchors
loom-verath anchor-verify --custody <custody> --ledger-id <ledger-id>
```

A successful verify prints `VERIFIED-TO-ANCHOR` and exits with code `0`.
Anchors sealed earlier with the local key stay valid while that key remains
in `trusted_keys.txt`.
