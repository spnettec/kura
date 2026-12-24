# Linux gateway bundle probe

Run on Linux with JDK 21 and the architecture of the gateway package. Use a
trusted, unpacked Core deb or ZIP. The probe creates temporary Equinox storage,
leaves the input tree unchanged and starts no application bundles. It needs no
network, existing gateway configuration or credentials.

From this directory, pass the absolute path to the extracted plugins directory.

```sh
./verify.sh /tmp/unpacked/opt/eclipse/kura_6.0.0-SNAPSHOT_linux/plugins
```

The wrapper compiles against the packaged framework alone. The probe resolves
all bundles under the start levels and reports missing mandatory requirements.
It compares duplicate files across levels and rejects conflicting contents.
It verifies that Jersey and the binding runtime use the same Jakarta XML Binding
API, round-trips an XML value, exercises both JSON mappers and the YAML mapper,
checks that JWT uses the packaged Jackson 2 mapper, and signs and verifies
a test token using the gateway's RS256 algorithm and a temporary key pair.
Both Jackson lines must use the same annotation classes.

To check a negative case, work in a disposable copy. Keep the shared annotations
and remove only the Jackson 2 Core and Databind JARs from the copy. The probe
must report the missing JWT imports. Older distributions with the obsolete
JAXB adapter report the missing javax.xml.bind packages instead.

This check covers resolution and serializer linkage. Validate service activation,
business deployment packages and stored configurations on a running gateway
before rolling out changes.
