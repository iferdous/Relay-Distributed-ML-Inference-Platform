package gateway

import (
	"encoding/json"
	"errors"
	"io"
	"mime"
	"net/http"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"
)

const maxBodyBytes = 16_384
const maxTextCharacters = 4_096

var errInvalidRequest = errors.New("invalid request")

func requestBudget(values []string, maximum time.Duration) (time.Duration, error) {
	if len(values) == 0 {
		return maximum, nil
	}
	if len(values) != 1 || strings.IndexFunc(values[0], func(r rune) bool { return r < '0' || r > '9' }) >= 0 {
		return 0, errInvalidRequest
	}
	ms, err := strconv.ParseUint(values[0], 10, 31)
	if err != nil || ms == 0 {
		return 0, errInvalidRequest
	}
	return min(maximum, time.Duration(ms)*time.Millisecond), nil
}

func predictionText(w http.ResponseWriter, r *http.Request) (string, error) {
	if r.ContentLength > maxBodyBytes {
		return "", &http.MaxBytesError{Limit: maxBodyBytes}
	}
	media, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if err != nil || media != "application/json" {
		return "", errInvalidRequest
	}
	body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, maxBodyBytes))
	if err != nil {
		return "", err
	}
	if !utf8.Valid(body) {
		return "", errInvalidRequest
	}
	decoder := json.NewDecoder(strings.NewReader(string(body)))
	start, err := decoder.Token()
	if err != nil || start != json.Delim('{') || !decoder.More() {
		return "", errInvalidRequest
	}
	key, err := decoder.Token()
	if err != nil || key != "text" {
		return "", errInvalidRequest
	}
	var raw json.RawMessage
	if err := decoder.Decode(&raw); err != nil || decoder.More() {
		return "", errInvalidRequest
	}
	if end, err := decoder.Token(); err != nil || end != json.Delim('}') {
		return "", errInvalidRequest
	}
	if _, err := decoder.Token(); !errors.Is(err, io.EOF) {
		return "", errInvalidRequest
	}

	var text string
	if json.Unmarshal(raw, &text) != nil || !validUnicodeEscapes(raw) ||
		strings.TrimSpace(text) == "" || utf8.RuneCountInString(text) > maxTextCharacters {
		return "", errInvalidRequest
	}
	return text, nil
}

// encoding/json otherwise silently replaces an unpaired surrogate with U+FFFD.
func validUnicodeEscapes(raw []byte) bool {
	for i := 0; i+1 < len(raw); i++ {
		if raw[i] != '\\' {
			continue
		}
		i++
		if raw[i] != 'u' || i+4 >= len(raw) {
			continue
		}
		code, _ := strconv.ParseUint(string(raw[i+1:i+5]), 16, 16)
		i += 4
		switch {
		case code >= 0xdc00 && code <= 0xdfff:
			return false
		case code >= 0xd800 && code <= 0xdbff:
			if i+6 >= len(raw) || string(raw[i+1:i+3]) != "\\u" {
				return false
			}
			low, err := strconv.ParseUint(string(raw[i+3:i+7]), 16, 16)
			if err != nil || low < 0xdc00 || low > 0xdfff {
				return false
			}
			i += 6
		}
	}
	return true
}
