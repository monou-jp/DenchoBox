# 同梱ソフトウェア

`denchobox/static/vendor/` 内のファイルにはそれぞれの配布条件が適用されます。有償契約でも第三者の権利は保持されます。バージョンは同梱時の記録です。

| 配布元 | 版 | ライセンス本文 |
|---|---|---|
| [Bootstrap](https://github.com/twbs/bootstrap) | 5.3.8 | [MIT](LICENSES/bootstrap.txt) |
| [Bootstrap Icons](https://github.com/twbs/icons) | 1.13.2 | [MIT](LICENSES/bootstrap-icons.txt) |
| [Alpine.js](https://github.com/alpinejs/alpine) | 3.17.4 | [MIT](LICENSES/alpinejs.txt) |
| [htmx](https://github.com/bigskysoftware/htmx) | 2.0.11 | [0BSD](LICENSES/htmx.org.txt) |
| [qrcode-generator](https://github.com/kazuhikoarase/qrcode-generator) | 1.5.2 | [MIT](LICENSES/qrcode-generator.txt) |
| [PDF.js](https://github.com/mozilla/pdf.js) | 4.10.38 | [Apache-2.0](denchobox/static/vendor/pdfjs/LICENSE) |

PDF.js の [CMaps](denchobox/static/vendor/pdfjs/cmaps/LICENSE)、[Foxit](denchobox/static/vendor/pdfjs/standard_fonts/LICENSE_FOXIT)、[Liberation](denchobox/static/vendor/pdfjs/standard_fonts/LICENSE_LIBERATION) にも個別の条件があります。Python パッケージは [requirements.txt](requirements.txt) または [requirements-production.txt](requirements-production.txt) から別途導入します。暗号化環境では [SQLCipher](https://www.zetetic.net/sqlcipher/)（sqlcipher3）と [libsodium](https://doc.libsodium.org/)（PyNaCl）を使用します。再配布時は各パッケージのライセンスを確認してください。
