package registry

import (
	"archive/tar"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strings"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/credentials"
	"github.com/aws/aws-sdk-go-v2/service/s3"
	"github.com/aws/smithy-go"
)

const MaxBundleBytes = 350 << 20
const objectPrefix = "sha256/"

var digestPattern = regexp.MustCompile(`^[a-f0-9]{64}$`)
var revisionPattern = regexp.MustCompile(`^[a-f0-9]{40}$`)
var trustedRepositories = map[string]string{
	"sentiment": "distilbert/distilbert-base-uncased-finetuned-sst-2-english",
	"embedding": "sentence-transformers/all-MiniLM-L6-v2",
}
var bundleFiles = []string{"onnx/model.onnx", "config.json", "tokenizer_config.json", "vocab.txt"}

type Manifest struct {
	Model   string `json:"model"`
	Version string `json:"version"`
	Source  struct {
		Repository string `json:"repository"`
		Revision   string `json:"revision"`
		License    string `json:"license"`
	} `json:"source"`
	Artifacts     map[string]string `json:"artifacts"`
	ArtifactBytes map[string]int64  `json:"artifact_bytes"`
	Runtime       struct {
		Provider      string `json:"provider"`
		Width         uint32 `json:"max_sequence_tokens"`
		Preprocessing string `json:"preprocessing_revision"`
		Output        struct {
			Name       string `json:"name"`
			Classes    int    `json:"classes"`
			Dimensions int    `json:"dimensions"`
		} `json:"output"`
	} `json:"runtime"`
}

type ArtifactStore interface {
	Put(context.Context, string, *os.File, int64) error
	Open(context.Context, string) (io.ReadCloser, error)
}

type S3Store struct {
	client *s3.Client
	bucket string
}

func NewS3(endpoint, bucket, key, secret string) (*S3Store, error) {
	if endpoint == "" || bucket == "" || key == "" || secret == "" {
		return nil, errors.New("missing S3 configuration")
	}
	if !strings.HasPrefix(endpoint, "http://") && !strings.HasPrefix(endpoint, "https://") {
		return nil, errors.New("S3 endpoint requires an HTTP or HTTPS URL")
	}
	cfg := aws.Config{Region: "us-east-1", Credentials: credentials.NewStaticCredentialsProvider(key, secret, ""),
		RequestChecksumCalculation: aws.RequestChecksumCalculationWhenRequired,
		ResponseChecksumValidation: aws.ResponseChecksumValidationWhenRequired}
	return &S3Store{bucket: bucket, client: s3.NewFromConfig(cfg, func(o *s3.Options) {
		o.BaseEndpoint, o.UsePathStyle = aws.String(endpoint), true
	})}, nil
}

func (s *S3Store) EnsureBucket(ctx context.Context) error {
	_, err := s.client.HeadBucket(ctx, &s3.HeadBucketInput{Bucket: &s.bucket})
	if err == nil {
		return nil
	}
	if !notFound(err) {
		return err
	}
	_, err = s.client.CreateBucket(ctx, &s3.CreateBucketInput{Bucket: &s.bucket})
	var response smithy.APIError
	if errors.As(err, &response) && response.ErrorCode() == "BucketAlreadyOwnedByYou" {
		return nil
	}
	return err
}

func notFound(err error) bool {
	var response smithy.APIError
	return errors.As(err, &response) && (response.ErrorCode() == "NotFound" || response.ErrorCode() == "NoSuchKey" || response.ErrorCode() == "NoSuchBucket")
}

func (s *S3Store) Put(ctx context.Context, digest string, content *os.File, size int64) error {
	if !digestPattern.MatchString(digest) {
		return errors.New("invalid bundle digest")
	}
	key := objectPrefix + digest + ".tar"
	head, err := s.client.HeadObject(ctx, &s3.HeadObjectInput{Bucket: &s.bucket, Key: &key})
	if err == nil {
		if aws.ToInt64(head.ContentLength) != size {
			return errors.New("digest path already has an unexpected size")
		}
		return nil
	}
	if !notFound(err) {
		return err
	}
	if _, err := content.Seek(0, io.SeekStart); err != nil {
		return err
	}
	_, err = s.client.PutObject(ctx, &s3.PutObjectInput{Bucket: &s.bucket, Key: &key, Body: content,
		ContentLength: &size, ContentType: aws.String("application/x-tar"), Metadata: map[string]string{"sha256": digest}})
	return err
}

func (s *S3Store) Open(ctx context.Context, digest string) (io.ReadCloser, error) {
	if !digestPattern.MatchString(digest) {
		return nil, errors.New("invalid bundle digest")
	}
	reply, err := s.client.GetObject(ctx, &s3.GetObjectInput{Bucket: &s.bucket, Key: aws.String(objectPrefix + digest + ".tar")})
	if err != nil {
		return nil, err
	}
	return reply.Body, nil
}

type FilesystemStore string

func (s FilesystemStore) Put(_ context.Context, digest string, content *os.File, size int64) error {
	if !digestPattern.MatchString(digest) {
		return errors.New("invalid bundle digest")
	}
	dest := filepath.Join(string(s), digest+".tar")
	f, err := os.CreateTemp(string(s), ".relay-upload-*")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	defer f.Close()
	if _, err = content.Seek(0, io.SeekStart); err != nil {
		return err
	}
	n, err := io.Copy(f, content)
	if err != nil {
		return err
	}
	if n != size {
		return errors.New("unexpected artifact size")
	}
	if err = f.Close(); err != nil {
		return err
	}
	if err = os.Link(f.Name(), dest); errors.Is(err, os.ErrExist) {
		prior, check := os.Stat(dest)
		if check != nil || prior.Size() != size {
			return errors.New("artifact collision")
		}
		return nil
	}
	return err
}

func (s FilesystemStore) Open(_ context.Context, digest string) (io.ReadCloser, error) {
	if !digestPattern.MatchString(digest) {
		return nil, errors.New("invalid bundle digest")
	}
	return os.Open(filepath.Join(string(s), digest+".tar"))
}

func spool(source io.Reader, dir string) (*os.File, string, int64, error) {
	file, err := os.CreateTemp(dir, ".relay-bundle-*")
	if err != nil {
		return nil, "", 0, err
	}
	hash := sha256.New()
	n, err := io.Copy(io.MultiWriter(file, hash), io.LimitReader(source, MaxBundleBytes+1))
	if err != nil || n < 1 || n > MaxBundleBytes {
		removeSpool(file)
		if err == nil {
			err = errors.New("invalid or oversized bundle")
		}
		return nil, "", 0, err
	}
	if _, err = file.Seek(0, io.SeekStart); err != nil {
		removeSpool(file)
		return nil, "", 0, err
	}
	return file, hex.EncodeToString(hash.Sum(nil)), n, nil
}

func removeSpool(file *os.File) {
	_ = file.Close()
	_ = os.Remove(file.Name())
}

// inspect accepts exactly the manifest and four regular files in a bounded
// tar. Extraction happens in private staging, with no paths taken from users.
func inspect(source io.Reader, dest string) (Manifest, []byte, error) {
	t := tar.NewReader(source)
	var manifest Manifest
	var raw []byte
	seen := make(map[string]int64)
	hashes := make(map[string]string)
	allowed := map[string]bool{"manifest.json": true}
	for _, name := range bundleFiles {
		allowed[name] = true
	}
	for {
		h, err := t.Next()
		if err == io.EOF {
			break
		}
		if err != nil {
			return manifest, nil, err
		}
		if _, exists := seen[h.Name]; exists || !allowed[h.Name] || h.Typeflag != tar.TypeReg || h.Size < 1 || h.Size > MaxBundleBytes {
			return manifest, nil, errors.New("unexpected tar entry, type, or size")
		}
		seen[h.Name] = h.Size
		hash := sha256.New()
		var out io.Writer = hash
		var file *os.File
		if dest != "" {
			name := filepath.Join(dest, h.Name)
			if err := os.MkdirAll(filepath.Dir(name), 0750); err != nil {
				return manifest, nil, err
			}
			file, err = os.OpenFile(name, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0640)
			if err != nil {
				return manifest, nil, err
			}
			out = io.MultiWriter(out, file)
		}
		if h.Name == "manifest.json" {
			if h.Size > 64<<10 {
				if file != nil {
					_ = file.Close()
				}
				return manifest, nil, errors.New("oversized manifest")
			}
			raw, err = io.ReadAll(t)
			if err == nil {
				_, err = out.Write(raw)
			}
		} else {
			_, err = io.Copy(out, t)
		}
		if file != nil {
			err = errors.Join(err, file.Close())
		}
		if err != nil {
			return manifest, nil, err
		}
		hashes[h.Name] = hex.EncodeToString(hash.Sum(nil))
	}
	if len(seen) != len(allowed) || json.Unmarshal(raw, &manifest) != nil {
		return manifest, nil, errors.New("missing or invalid bundle manifest")
	}
	if manifest.Source.Repository == "" || manifest.Source.Repository != trustedRepositories[manifest.Model] ||
		!revisionPattern.MatchString(manifest.Source.Revision) || manifest.Source.License != "Apache-2.0" ||
		manifest.Runtime.Provider != "CPUExecutionProvider" || manifest.Runtime.Width != 128 ||
		manifest.Runtime.Preprocessing != "bert-wordpiece-v1" || len(manifest.Artifacts) != 4 || len(manifest.ArtifactBytes) != 4 {
		return manifest, nil, errors.New("untrusted artifact provenance or unsupported runtime")
	}
	output := manifest.Runtime.Output
	if manifest.Model == "sentiment" && (output.Name != "logits" || output.Classes != 2) ||
		manifest.Model == "embedding" && (output.Name != "last_hidden_state" || output.Dimensions != 384) {
		return manifest, nil, errors.New("unsupported model output")
	}
	for _, name := range bundleFiles {
		if hashes[name] != manifest.Artifacts[name] || seen[name] != manifest.ArtifactBytes[name] {
			return manifest, nil, fmt.Errorf("manifest hash or size mismatch for %s", name)
		}
	}
	return manifest, raw, nil
}

func Materialize(ctx context.Context, store ArtifactStore, digest, destination string) error {
	source, err := store.Open(ctx, digest)
	if err != nil {
		return err
	}
	defer source.Close()
	dir := filepath.Dir(destination)
	file, actual, _, err := spool(source, dir)
	if err != nil {
		return err
	}
	defer removeSpool(file)
	if actual != digest {
		return errors.New("downloaded bundle digest mismatch")
	}
	staging, err := os.MkdirTemp(dir, ".relay-unpack-*")
	if err != nil {
		return err
	}
	defer os.RemoveAll(staging)
	if _, _, err = inspect(file, staging); err != nil {
		return err
	}
	// A retried init container may already have published this bundle.
	if info, err := os.Lstat(destination); err == nil {
		if !info.IsDir() {
			return errors.New("bundle destination is not a directory")
		}
		for _, name := range append([]string{"manifest.json"}, bundleFiles...) {
			safe, err := filepath.EvalSymlinks(filepath.Join(destination, name))
			if err != nil {
				return err
			}
			root, err := filepath.EvalSymlinks(destination)
			if err != nil {
				return err
			}
			if safe != filepath.Join(root, name) {
				return errors.New("existing bundle contains an unexpected symlink")
			}
			equal, err := sameFileDigest(safe, filepath.Join(staging, name))
			if err != nil {
				return err
			}
			if !equal {
				return errors.New("bundle destination already contains different data")
			}
		}
		return nil
	} else if !errors.Is(err, os.ErrNotExist) {
		return err
	}
	return os.Rename(staging, destination)
}

func sameFileDigest(a, b string) (bool, error) {
	hash := func(path string) (string, error) {
		info, err := os.Stat(path)
		if err != nil {
			return "", err
		}
		if !info.Mode().IsRegular() || info.Size() > MaxBundleBytes {
			return "", errors.New("existing bundle contains an invalid file")
		}
		file, err := os.Open(path)
		if err != nil {
			return "", err
		}
		defer file.Close()
		h := sha256.New()
		if _, err := io.Copy(h, io.LimitReader(file, MaxBundleBytes+1)); err != nil {
			return "", err
		}
		return hex.EncodeToString(h.Sum(nil)), nil
	}
	first, err := hash(a)
	if err != nil {
		return false, err
	}
	second, err := hash(b)
	return first == second, err
}
