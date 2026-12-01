# SPDX-License-Identifier: EPL-2.0
"""Build a shared Paho bundle from pinned binary and source release inputs."""

from hashlib import sha256
from pathlib import Path
import sys
from zipfile import ZipFile


BINARY_SHA256 = "59914287adac506a28d5e8172eed262a22605f3df4d426b9d92f41dae2448185"
SOURCE_SHA256 = "ba578ccc2bbf9770a32fa922f96c05b0c1ce18f89b1caa8ad179deea914c7ab1"
MODULE = "org/eclipse/paho/client/mqttv3/internal/SSLNetworkModule"
ORIGINAL_SNI = """			SSLParameters sslParameters = new SSLParameters();
			List<SNIServerName> sniHostNames = new ArrayList<SNIServerName>(1);
			sniHostNames.add(new SNIHostName(host));
			sslParameters.setServerNames(sniHostNames);"""
IP_AWARE_SNI = r"""			SSLParameters sslParameters = ((SSLSocket)socket).getSSLParameters();
			List<SNIServerName> sniHostNames = new ArrayList<SNIServerName>(1);
			// RFC 6066 HostName is only for DNS names. Keep the literal peer
			// address for JSSE certificate verification without emitting SNI.
			String octet = "(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)";
			if (host.indexOf(':') < 0 && !host.matches(octet + "(?:\\." + octet + "){3}")) {
				sniHostNames.add(new SNIHostName(host));
			}
			sslParameters.setServerNames(sniHostNames);"""


def verify(path, expected):
    if sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError(f"Unexpected SHA-256 for {path.name}")


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError("Paho source or manifest does not match the pinned release")
    return text.replace(old, new)


def prepare(directory):
    inputs = directory / "paho-inputs"
    binary, sources = inputs / "upstream.jar", inputs / "upstream-sources.jar"
    verify(binary, BINARY_SHA256)
    verify(sources, SOURCE_SHA256)
    with ZipFile(sources) as archive:
        source = archive.read(MODULE + ".java").decode("utf-8")
    source = replace_once(source, ORIGINAL_SNI, IP_AWARE_SNI)
    source = replace_once(
        source, "SSLParameters sslParams = new SSLParameters();",
        "SSLParameters sslParams = ((SSLSocket) socket).getSSLParameters();")
    generated = directory / "paho-source" / (MODULE + ".java")
    generated.parent.mkdir(parents=True, exist_ok=True)
    generated.write_text(source, encoding="utf-8")

    output = directory / "classes"
    with ZipFile(binary) as archive:
        manifest = archive.read("META-INF/MANIFEST.MF").decode("utf-8").split("\r\n\r\n", 1)[0]
        omitted = {"META-INF/MANIFEST.MF", "META-INF/ECLIPSE_.SF", "META-INF/ECLIPSE_.RSA", MODULE + ".class"}
        for member in archive.infolist():
            if not member.is_dir() and member.filename not in omitted:
                target = output / member.filename
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(member))
    manifest = replace_once(manifest, "Bundle-Version: 1.2.5", "Bundle-Version: 1.2.5.yofc1")
    manifest = replace_once(manifest, "Bundle-RequiredExecutionEnvironment: JavaSE-1.7",
                            "Bundle-RequiredExecutionEnvironment: JavaSE-1.8")
    (directory / "paho-manifest.mf").write_bytes((manifest + "\r\n\r\n").encode("utf-8"))


if __name__ == "__main__":
    prepare(Path(sys.argv[1]))
