// Package batcher bounds and schedules compatible inference calls.
package batcher

import (
	"container/list"
	"context"
	"errors"
	"sync"
	"time"
)

const MaxBatchItems = 32

var (
	ErrQueueFull = errors.New("batch queue is full")
	ErrQueueWait = errors.New("batch queue wait expired")
	ErrClosed    = errors.New("batch scheduler is closed")
	ErrKey       = errors.New("unknown inference compatibility key or missing request deadline")
	ErrProtocol  = errors.New("worker returned an invalid batch")
)

// Key describes the tensor contract resolved before admission.
type Key struct {
	Model, Version string
	Schema, Width  uint32
}

type Item struct {
	ID, Text   string
	Context    context.Context
	QueueUntil time.Time
}

type Result struct {
	ID         string
	Label      string
	Confidence float64
	Truncated  bool
	Embedding  []float32
	Err        error
}

type Config struct {
	Keys                        []Key
	DynamicKeys                 bool
	MaxItems, Slots             int
	QueueItems, PerKeyItems     int
	QueueBytes, PerKeyBytes     int
	Formation, QueueWait        time.Duration
	RPCLimit, DeadlineReserve   time.Duration
	LatencyTarget, ItemEstimate time.Duration
}

type Dispatch struct {
	Reason                      string
	Items                       int
	FormationWait, CapacityWait []time.Duration
	BudgetLimited               bool
}

// ModelLoad counts mutually exclusive queue and dispatch reservations.
type ModelLoad struct {
	Queued, Active int
	Oldest         time.Duration
}

type Snapshot struct {
	QueuedItems, QueuedBytes, ActiveBatches, ActiveKeys int
}

type RunBatch func(context.Context, Key, []Item) ([]Result, error)

type pending struct {
	context  context.Context
	item     Item
	deadline time.Time
	queuedAt time.Time
	bytes    int
	position *list.Element
	result   chan Result
}

type queue struct {
	items   list.List
	bytes   int
	readyAt time.Time
	reason  string
}

type group struct {
	key      Key
	requests []*pending
	dispatch Dispatch
}

type Scheduler struct {
	cfg     Config
	run     RunBatch
	observe func(Dispatch)
	indices map[Key]int

	ctx    context.Context
	cancel context.CancelFunc
	wake   chan struct{}
	done   chan struct{}
	work   sync.WaitGroup

	mu          sync.Mutex
	queues      map[int]*queue
	cursor      int
	active      int
	activeItems map[Key]int
	items       int
	bytes       int
}

func New(cfg Config, run RunBatch, observe func(Dispatch)) (*Scheduler, error) {
	if (!cfg.DynamicKeys && len(cfg.Keys) == 0) || len(cfg.Keys) > 64 || (cfg.DynamicKeys && len(cfg.Keys) != 0) || run == nil ||
		cfg.MaxItems < 1 || cfg.MaxItems > MaxBatchItems || cfg.Slots < 1 || cfg.Slots > 64 ||
		cfg.PerKeyItems < cfg.MaxItems || cfg.QueueItems < cfg.PerKeyItems ||
		cfg.PerKeyBytes < 1 || cfg.QueueBytes < cfg.PerKeyBytes ||
		cfg.Formation < 0 || cfg.QueueWait <= cfg.Formation ||
		cfg.RPCLimit <= 0 || cfg.DeadlineReserve < 0 || cfg.DeadlineReserve >= cfg.RPCLimit ||
		cfg.LatencyTarget < 0 || cfg.ItemEstimate < 0 || (cfg.LatencyTarget == 0) != (cfg.ItemEstimate == 0) ||
		cfg.ItemEstimate > time.Second {
		return nil, errors.New("invalid batch scheduler limits")
	}
	indices := make(map[Key]int, len(cfg.Keys))
	for i, key := range cfg.Keys {
		if _, exists := indices[key]; exists || key.Model == "" || key.Version == "" || key.Width == 0 || key.Schema == 0 {
			return nil, errors.New("invalid or duplicate batch key")
		}
		indices[key] = i
	}
	cfg.Keys = append([]Key(nil), cfg.Keys...)
	if cfg.DynamicKeys {
		cfg.Keys = make([]Key, 64)
	}
	ctx, cancel := context.WithCancel(context.Background())
	s := &Scheduler{
		cfg: cfg, run: run, observe: observe, indices: indices, ctx: ctx, cancel: cancel,
		wake: make(chan struct{}, 1), done: make(chan struct{}), queues: make(map[int]*queue), activeItems: make(map[Key]int),
	}
	go s.loop()
	return s, nil
}

// Close rejects queued requests and waits for dispatch goroutines to finish.
func (s *Scheduler) Close() {
	s.cancel()
	<-s.done
	s.work.Wait()
}

func (s *Scheduler) Stats() Snapshot {
	s.mu.Lock()
	defer s.mu.Unlock()
	return Snapshot{s.items, s.bytes, s.active, len(s.queues)}
}

// Load takes an atomic snapshot of the queues and dispatches across models.
func (s *Scheduler) Load(now time.Time) map[Key]ModelLoad {
	s.mu.Lock()
	defer s.mu.Unlock()
	loads := make(map[Key]ModelLoad, len(s.queues)+len(s.activeItems))
	for key, active := range s.activeItems {
		loads[key] = ModelLoad{Active: active}
	}
	for index, queue := range s.queues {
		key := s.cfg.Keys[index]
		load := loads[key]
		load.Queued = queue.items.Len()
		load.Oldest = max(0, now.Sub(queue.items.Front().Value.(*pending).queuedAt))
		loads[key] = load
	}
	return loads
}

// Submit admits one item and waits for its own outcome. onAdmit runs once,
// outside the scheduler lock, after the item owns queue capacity.
func (s *Scheduler) Submit(ctx context.Context, key Key, item Item, onAdmit func()) Result {
	deadline, bounded := ctx.Deadline()
	if !bounded || item.ID == "" || !validKey(key) {
		return Result{Err: ErrKey}
	}
	if err := ctx.Err(); err != nil {
		return Result{Err: err}
	}
	now := time.Now()
	if !now.Add(s.cfg.DeadlineReserve).Before(deadline) {
		return Result{Err: context.DeadlineExceeded}
	}
	request := &pending{
		context: ctx, item: item, deadline: deadline, queuedAt: now,
		bytes: len(item.ID) + len(item.Text), result: make(chan Result, 1),
	}
	index, err := s.enqueue(key, request)
	if err != nil {
		return Result{Err: err}
	}
	if onAdmit != nil {
		onAdmit()
	}
	s.signal()
	select {
	case result := <-request.result:
		if err := ctx.Err(); err != nil {
			return Result{Err: err}
		}
		return result
	case <-ctx.Done():
		s.mu.Lock()
		if request.position != nil {
			s.remove(index, s.queues[index], request)
		}
		s.mu.Unlock()
		s.signal()
		return Result{Err: ctx.Err()}
	}
}

func validKey(key Key) bool {
	return key.Model != "" && key.Version != "" && key.Schema != 0 && key.Width != 0
}

func (s *Scheduler) enqueue(key Key, request *pending) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.ctx.Err() != nil {
		return 0, ErrClosed
	}
	if request.context.Err() != nil {
		return 0, request.context.Err()
	}
	index, known := s.indices[key]
	if !known && !s.cfg.DynamicKeys {
		return 0, ErrKey
	}
	var q *queue
	if known {
		q = s.queues[index]
	}
	if s.items >= s.cfg.QueueItems || request.bytes > s.cfg.QueueBytes-s.bytes ||
		request.bytes > s.cfg.PerKeyBytes ||
		(q != nil && (q.items.Len() >= s.cfg.PerKeyItems || request.bytes > s.cfg.PerKeyBytes-q.bytes)) {
		return 0, ErrQueueFull
	}
	if !known {
		index = -1
		for i, existing := range s.cfg.Keys {
			if existing == (Key{}) {
				index = i
				break
			}
		}
		if index < 0 {
			return 0, ErrQueueFull
		}
		s.cfg.Keys[index], s.indices[key] = key, index
	}
	if q == nil {
		q = &queue{}
		s.queues[index] = q
	}
	request.position = q.items.PushBack(request)
	q.bytes += request.bytes
	s.items++
	s.bytes += request.bytes
	return index, nil
}

func (s *Scheduler) remove(index int, q *queue, request *pending) {
	q.items.Remove(request.position)
	request.position = nil
	q.bytes -= request.bytes
	s.items--
	s.bytes -= request.bytes
	if q.items.Len() == 0 {
		delete(s.queues, index)
		if s.cfg.DynamicKeys {
			delete(s.indices, s.cfg.Keys[index])
			s.cfg.Keys[index] = Key{}
		}
	}
}

func (s *Scheduler) signal() {
	select {
	case s.wake <- struct{}{}:
	default:
	}
}

func (s *Scheduler) loop() {
	defer close(s.done)
	for {
		next, wakeAt := s.next(time.Now())
		if next != nil {
			s.work.Add(1)
			go s.execute(next)
			continue
		}
		if s.ctx.Err() != nil {
			s.clear()
			return
		}

		var timer *time.Timer
		var tick <-chan time.Time
		if !wakeAt.IsZero() {
			timer = time.NewTimer(time.Until(wakeAt))
			tick = timer.C
		}
		select {
		case <-s.ctx.Done():
		case <-s.wake:
		case <-tick:
		}
		if timer != nil {
			timer.Stop()
		}
	}
}

func (s *Scheduler) clear() {
	s.mu.Lock()
	defer s.mu.Unlock()
	for index, q := range s.queues {
		for q.items.Len() > 0 {
			request := q.items.Front().Value.(*pending)
			s.remove(index, q, request)
			request.result <- Result{Err: ErrClosed}
		}
	}
}

func (s *Scheduler) execute(batch *group) {
	defer s.work.Done()
	defer func() {
		s.mu.Lock()
		s.active--
		s.activeItems[batch.key] -= len(batch.requests)
		if s.activeItems[batch.key] == 0 {
			delete(s.activeItems, batch.key)
		}
		s.mu.Unlock()
		s.signal()
	}()

	// The dispatch goroutine can start after reservation, so recheck lifetimes
	// before joining callers into the shared RPC and taking its deadline.
	now := time.Now()
	var latest time.Time
	live := make([]*pending, 0, len(batch.requests))
	items := make([]Item, 0, len(batch.requests))
	timings := Dispatch{Reason: batch.dispatch.Reason, BudgetLimited: batch.dispatch.BudgetLimited}
	for i, request := range batch.requests {
		err := request.context.Err()
		if err == nil && !now.Before(completeBy(request, s.cfg.DeadlineReserve)) {
			err = context.DeadlineExceeded
		}
		if err != nil {
			request.result <- Result{Err: err}
			continue
		}
		live = append(live, request)
		item := request.item
		item.Context = request.context
		item.QueueUntil = request.queuedAt.Add(s.cfg.QueueWait)
		items = append(items, item)
		timings.FormationWait = append(timings.FormationWait, batch.dispatch.FormationWait[i])
		timings.CapacityWait = append(timings.CapacityWait, batch.dispatch.CapacityWait[i])
		if request.deadline.After(latest) {
			latest = request.deadline
		}
	}
	if len(items) == 0 {
		return
	}

	ctx, cancel := context.WithDeadline(s.ctx, firstTime(latest, now.Add(s.cfg.RPCLimit)))
	defer cancel()
	if s.observe != nil {
		timings.Items = len(items)
		s.observe(timings)
	}
	results, err := s.run(ctx, batch.key, items)
	var byID map[string]Result
	if err == nil {
		byID, err = match(items, results)
	}
	for _, request := range live {
		result := byID[request.item.ID]
		if err != nil {
			result = Result{Err: err}
		}
		request.result <- result
	}
}

func match(items []Item, results []Result) (map[string]Result, error) {
	if len(items) != len(results) {
		return nil, ErrProtocol
	}
	expected := make(map[string]Result, len(items))
	for _, item := range items {
		expected[item.ID] = Result{}
	}
	for _, result := range results {
		prior, exists := expected[result.ID]
		if !exists || prior.ID != "" {
			return nil, ErrProtocol
		}
		expected[result.ID] = result
	}
	return expected, nil
}
