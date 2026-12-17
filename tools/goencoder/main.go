// A reference canonical encoder, so the Python one can be held to Go's actual bytes in CI.
//
// This exists because canon-v5 says "minimal escaping" and the enclave's request hashing does not
// follow it (tools/probe_escapes.py, measured 2026-12-14). A test that asserts canonical_json
// against this program's output records WHICH rule each direction uses, so the next change to
// either side fails a test instead of silently making receipts unverifiable.
//
// Reads one JSON document from stdin, writes two lines:
//   escapehtml <canonical bytes, Go default: <, >, & escaped>
//   raw        <canonical bytes, SetEscapeHTML(false)>
//
// Sorted keys, compact separators, and the two-character escapes Go uses for \n \r \t \b \f.
package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"sort"
)

func encode(v any, escapeHTML bool) (string, error) {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(escapeHTML)
	enc.SetIndent("", "")
	if err := enc.Encode(v); err != nil {
		return "", err
	}
	return string(bytes.TrimRight(buf.Bytes(), "\n")), nil
}

func main() {
	raw, err := io.ReadAll(os.Stdin)
	if err != nil {
		fmt.Fprintln(os.Stderr, "read:", err)
		os.Exit(2)
	}
	var doc any
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	if err := dec.Decode(&doc); err != nil {
		fmt.Fprintln(os.Stderr, "decode:", err)
		os.Exit(2)
	}
	// json.Marshal sorts map keys already; be explicit so the intent survives a refactor.
	_ = sort.Strings

	escaped, err := encode(doc, true)
	if err != nil {
		fmt.Fprintln(os.Stderr, "encode:", err)
		os.Exit(2)
	}
	plain, err := encode(doc, false)
	if err != nil {
		fmt.Fprintln(os.Stderr, "encode:", err)
		os.Exit(2)
	}
	fmt.Printf("escapehtml %s\n", escaped)
	fmt.Printf("raw %s\n", plain)
}
