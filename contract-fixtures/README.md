# Connector contract fixtures

`contract.json` contains version 1 test vectors for any language. The file ships
with the connector package and can also be used on its own.

| Section | What to compare |
| --- | --- |
| `canonical` | Encode each JSON `value` and compare the UTF-8 bytes with `encoded`. |
| `definitions` | Hash each canonical action `definition` with SHA-256 and compare the lowercase hex `fingerprint`. |
| `schemas` | Validate values as received and compare each result with `accepted`. |
| `invalidSchemas` | Reject each unsupported schema when loading it. |
| `requests` | Run the HTTP examples in order. Compare `status`, the parsed success `reply` when provided, and the lowercase SHA-256 `binding` of each canonical execution envelope. |

Canonical JSON sorts object keys by UTF-16 code units and preserves array order.
It uses compact ECMAScript JSON string and binary64 number encoding, including
`-0` as `0` and the ECMAScript thresholds for decimal and exponent notation.
Keep Unicode as received. The numeric cases include values beyond the safe
integer range to check that readers round them to binary64 as JavaScript does.

Session replies record the expected identity. Validate `expiresAt` separately as a future UTC timestamp. Error cases record the expected status.

Credential names in the HTTP examples refer to users in a fictional project
tracker. Start at revision 3 for project `prj-apollo`, named Apollo and visible
to tenant `acme`. The editor and viewer belong to `acme`, and the outsider
belongs to `globex`. The editor and outsider can attempt renames. Supply your
own test credentials for the recorded roles.
