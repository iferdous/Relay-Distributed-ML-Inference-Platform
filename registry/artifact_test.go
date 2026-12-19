package registry

import (
	"archive/tar"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

func fixture(t *testing.T, extra string) []byte {
	t.Helper()
	var source Manifest
	source.Model, source.Version = "embedding", "v1"
	source.Source.Repository = trustedRepositories[source.Model]
	source.Source.Revision = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
	source.Source.License = "Apache-2.0"
	source.Runtime.Provider, source.Runtime.Width = "CPUExecutionProvider", 128
	source.Runtime.Preprocessing = "bert-wordpiece-v1"
	source.Runtime.Output.Name, source.Runtime.Output.Dimensions = "last_hidden_state", 384
	source.Artifacts, source.ArtifactBytes = make(map[string]string), make(map[string]int64)
	for _, path := range bundleFiles {
		sum := sha256.Sum256([]byte(path))
		source.Artifacts[path], source.ArtifactBytes[path] = hex.EncodeToString(sum[:]), int64(len(path))
	}
	raw, err := json.Marshal(source)
	if err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	tarball := tar.NewWriter(&out)
	write := func(name string, data []byte) {
		t.Helper()
		if err := tarball.WriteHeader(&tar.Header{Name: name, Mode: 0640, Size: int64(len(data))}); err != nil {
			t.Fatal(err)
		}
		if _, err := tarball.Write(data); err != nil {
			t.Fatal(err)
		}
	}
	write("manifest.json", raw)
	for _, path := range bundleFiles {
		write(path, []byte(path))
	}
	if extra != "" {
		write(extra, []byte("unexpected"))
	}
	if err := tarball.Close(); err != nil {
		t.Fatal(err)
	}
	return out.Bytes()
}

func TestFilesystemMaterializeChecksDigestAndPreservesExistingDirectory(t *testing.T) {
	ctx := context.Background()
	tmp := t.TempDir()
	store := FilesystemStore(tmp)
	file, digest, size, err := spool(bytes.NewReader(fixture(t, "")), tmp)
	if err != nil {
		t.Fatal(err)
	}
	defer removeSpool(file)
	if err := store.Put(ctx, digest, file, size); err != nil {
		t.Fatal(err)
	}
	dest := filepath.Join(tmp, "model")
	for range 2 {
		if err := Materialize(ctx, store, digest, dest); err != nil {
			t.Fatal(err)
		}
	}
	path := filepath.Join(dest, "vocab.txt")
	if err := os.WriteFile(path, []byte("prior bytes"), 0640); err != nil {
		t.Fatal(err)
	}
	if err := Materialize(ctx, store, digest, dest); err == nil {
		t.Fatal("overwrote different bytes")
	}
	old, err := os.ReadFile(path)
	if err != nil || string(old) != "prior bytes" {
		t.Fatalf("prior bundle changed: %q %v", old, err)
	}
	if err := os.WriteFile(filepath.Join(tmp, digest+".tar"), []byte("damaged"), 0640); err != nil {
		t.Fatal(err)
	}
	if err := Materialize(ctx, store, digest, filepath.Join(tmp, "other")); err == nil {
		t.Fatal("accepted bad object digest")
	}
}

func TestArchiveRejectsUnexpectedEntries(t *testing.T) {
	if _, _, err := inspect(bytes.NewReader(fixture(t, "not-an-artifact")), ""); err == nil {
		t.Fatal("accepted an unknown entry")
	}
}
