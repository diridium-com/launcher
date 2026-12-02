// Copyright (c) Diridium Technologies Inc. All rights reserved.
// Licensed under the MPL-2.0 License. See LICENSE file in the project root.

//! Finding the OIE web administrator an engine serves itself.
//!
//! The Web Support plugin installs the web administrator into the engine as
//! `oie-webadmin.war`, and the engine mounts every war in its `webapps` folder
//! at `<context path>/<war name>`. So an engine with Web Support serves it at
//! `<engine address>/oie-webadmin/`. A web administrator run with Node or
//! Docker listens on its own port and can't be found from the engine's
//! address, so it isn't looked for.

use std::time::Duration;

use anyhow::{bail, Result};
use reqwest::{redirect, StatusCode, Url};

/// The web administrator's address for a connection's configured address: the
/// folder launch fetches the JNLP from, plus `oie-webadmin/`. Sharing launch's
/// base means a context path, a trailing slash and an address that names the
/// JNLP file all resolve the same way they do for launch.
pub(crate) fn web_admin_url(address: &str) -> Result<String> {
    let (_, base) = crate::webstart::split_jnlp_url(address)?;
    let url = format!("{}/oie-webadmin/", base);
    // The URL goes to the operating system's opener, so only web addresses.
    let scheme = Url::parse(&url)?.scheme().to_string();
    if scheme != "http" && scheme != "https" {
        bail!("not a web address: {}", url);
    }
    Ok(url)
}

/// Whether the engine serves the web administrator at `url`: a HEAD request,
/// redirects not followed, answered with 200.
///
/// Measured on OIE 4.7.0: the path is a 404 without Web Support and a 200 with
/// it. Redirects are not followed because the engine's landing page at `/`
/// answers 200 with or without Web Support, so a redirect to it (from a proxy,
/// say) would otherwise read as a web administrator.
///
/// Certificate errors are ignored, as the connection list's reachability check
/// ignores them. This only decides whether to show a button, and the browser
/// that opens the page checks the certificate itself.
pub(crate) fn serves_web_admin(url: &str) -> Result<bool> {
    let client = reqwest::blocking::Client::builder()
        .use_native_tls()
        .danger_accept_invalid_certs(true)
        // On Linux (OpenSSL) the line above already skips the name check, so
        // no test can show this one doing anything there. It stays so the
        // behaviour doesn't depend on each platform's TLS library.
        .danger_accept_invalid_hostnames(true)
        .redirect(redirect::Policy::none())
        .connect_timeout(Duration::from_secs(2))
        .timeout(Duration::from_secs(5))
        .build()?;
    let resp = client.head(url).send()?;
    Ok(resp.status() == StatusCode::OK)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn web_admin_url_follows_the_launch_base() -> Result<()> {
        let cases = [
            ("https://engine:8443", "https://engine:8443/oie-webadmin/"),
            ("https://engine:8443/", "https://engine:8443/oie-webadmin/"),
            ("https://engine", "https://engine/oie-webadmin/"),
            ("http://engine:8080", "http://engine:8080/oie-webadmin/"),
            // A context path: the engine mounts wars under it.
            ("https://engine:8443/mirth", "https://engine:8443/mirth/oie-webadmin/"),
            ("https://engine:8443/mirth/", "https://engine:8443/mirth/oie-webadmin/"),
            // An address that names the JNLP file itself.
            ("https://engine:8443/webstart.jnlp", "https://engine:8443/oie-webadmin/"),
            ("https://engine:8443/mirth/webstart.jnlp", "https://engine:8443/mirth/oie-webadmin/"),
        ];
        for (address, expected) in cases {
            assert_eq!(web_admin_url(address)?, expected, "address {}", address);
        }
        Ok(())
    }

    #[test]
    fn web_admin_url_refuses_anything_but_http_and_https() {
        for address in ["file:///home/user/engine", "javascript:alert(1)", "ftp://engine/"] {
            assert!(web_admin_url(address).is_err(), "address {} was accepted", address);
        }
    }

    /// An HTTPS server with a self-signed certificate for a name other than
    /// the address the client uses, as most engines have. The first request
    /// gets `first_response`; any later one gets a 200, so a client that
    /// followed a redirect would be caught reading it. Serves for a second
    /// after the first request, then returns every request line it saw.
    fn serve_tls(first_response: &'static str) -> (String, std::thread::JoinHandle<Vec<String>>) {
        use std::io::{Read, Write};
        use std::net::TcpListener;
        use std::time::Instant;

        let cert = rcgen::generate_simple_self_signed(vec!["engine.example".to_string()])
            .expect("generate self-signed cert");
        let server_config = std::sync::Arc::new(
            rustls::ServerConfig::builder()
                .with_no_client_auth()
                .with_single_cert(
                    vec![rustls::pki_types::CertificateDer::from(cert.cert.der().to_vec())],
                    rustls::pki_types::PrivateKeyDer::try_from(cert.key_pair.serialize_der())
                        .expect("private key"),
                )
                .expect("server config"),
        );

        let listener = TcpListener::bind("127.0.0.1:0").expect("bind ephemeral port");
        let addr = listener.local_addr().expect("local addr");
        listener.set_nonblocking(true).expect("nonblocking listener");

        let handle = std::thread::spawn(move || {
            let mut lines = Vec::new();
            let started = Instant::now();
            let mut deadline = started + Duration::from_secs(10);
            while Instant::now() < deadline {
                let mut stream = match listener.accept() {
                    Ok((s, _)) => s,
                    Err(_) => {
                        std::thread::sleep(Duration::from_millis(20));
                        continue;
                    }
                };
                let _ = stream.set_nonblocking(false);
                let Ok(mut conn) = rustls::ServerConnection::new(server_config.clone()) else {
                    continue;
                };
                let mut tls = rustls::Stream::new(&mut conn, &mut stream);
                // Read until the end of the request head.
                let mut req = Vec::new();
                let mut buf = [0u8; 1024];
                while !req.windows(4).any(|w| w == b"\r\n\r\n") {
                    match tls.read(&mut buf) {
                        Ok(0) | Err(_) => break,
                        Ok(n) => req.extend_from_slice(&buf[..n]),
                    }
                }
                if let Some(line) = String::from_utf8_lossy(&req).lines().next() {
                    lines.push(line.to_string());
                }
                let resp = if lines.len() == 1 {
                    first_response
                } else {
                    "HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                };
                let _ = tls.write_all(resp.as_bytes());
                let _ = tls.flush();
                deadline = Instant::now() + Duration::from_secs(1);
            }
            lines
        });

        (format!("https://127.0.0.1:{}/oie-webadmin/", addr.port()), handle)
    }

    #[test]
    fn a_200_means_the_engine_serves_the_web_admin() {
        let (url, server) =
            serve_tls("HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
        assert!(serves_web_admin(&url).expect("request"));
        assert_eq!(server.join().unwrap(), vec!["HEAD /oie-webadmin/ HTTP/1.1"]);
    }

    #[test]
    fn a_404_means_it_does_not() {
        let (url, server) =
            serve_tls("HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
        assert!(!serves_web_admin(&url).expect("request"));
        assert_eq!(server.join().unwrap().len(), 1);
    }

    #[test]
    fn a_redirect_is_not_followed_and_does_not_count() {
        let (url, server) = serve_tls(
            "HTTP/1.1 302 Found\r\nLocation: /\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
        );
        assert!(!serves_web_admin(&url).expect("request"));
        // One request only: following the redirect would have been a second.
        assert_eq!(server.join().unwrap(), vec!["HEAD /oie-webadmin/ HTTP/1.1"]);
    }

    #[test]
    fn an_engine_that_is_not_listening_is_an_error() {
        let port = std::net::TcpListener::bind("127.0.0.1:0")
            .and_then(|l| l.local_addr())
            .expect("free port")
            .port();
        assert!(serves_web_admin(&format!("https://127.0.0.1:{}/oie-webadmin/", port)).is_err());
    }
}
