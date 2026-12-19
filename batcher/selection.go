package batcher

import (
	"context"
	"time"
)

func firstTime(a, b time.Time) time.Time {
	if a.IsZero() || !b.IsZero() && b.Before(a) {
		return b
	}
	return a
}

func completeBy(request *pending, reserve time.Duration) time.Time {
	return request.deadline.Add(-reserve)
}

// next marks each eligible queue without waiting for a worker slot. Formation
// time and the delay after eligibility can therefore be observed separately.
func (s *Scheduler) next(now time.Time) (*group, time.Time) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.ctx.Err() != nil {
		return nil, time.Time{}
	}
	var wakeAt time.Time
	choice := -1
	for step := range s.cfg.Keys {
		index := (s.cursor + step) % len(s.cfg.Keys)
		q := s.queues[index]
		if q == nil {
			continue
		}
		urgent := s.prune(index, q, now, &wakeAt)
		if q.items.Len() == 0 {
			continue
		}
		formation := q.items.Front().Value.(*pending).queuedAt.Add(s.cfg.Formation)
		if q.readyAt.IsZero() {
			switch {
			case q.items.Len() >= s.cfg.MaxItems:
				q.readyAt, q.reason = now, "full"
			case !now.Before(urgent) && urgent.Before(formation):
				q.readyAt, q.reason = urgent, "deadline"
			case !now.Before(formation):
				q.readyAt, q.reason = formation, "timer"
			default:
				wakeAt = firstTime(wakeAt, firstTime(formation, urgent))
			}
		}
		if choice == -1 && s.active < s.cfg.Slots && !q.readyAt.IsZero() {
			choice = index
		}
	}
	if choice < 0 {
		return nil, wakeAt
	}
	return s.reserve(choice, s.queues[choice], now), wakeAt
}

func (s *Scheduler) prune(index int, q *queue, now time.Time, wakeAt *time.Time) time.Time {
	var urgent time.Time
	for entry := q.items.Front(); entry != nil; {
		request := entry.Value.(*pending)
		entry = entry.Next()
		cutoff := completeBy(request, s.cfg.DeadlineReserve)
		queueEnd := request.queuedAt.Add(s.cfg.QueueWait)
		err := request.context.Err()
		switch {
		case err != nil:
		case !now.Before(cutoff):
			err = context.DeadlineExceeded
		case !now.Before(queueEnd):
			err = ErrQueueWait
		default:
			*wakeAt = firstTime(*wakeAt, firstTime(cutoff, queueEnd))
			// Flush early when a caller approaches its execution reserve.
			at := cutoff.Add(-s.cfg.Formation)
			urgent = firstTime(urgent, at)
			continue
		}
		s.remove(index, q, request)
		request.result <- Result{Err: err}
	}
	return urgent
}

func (s *Scheduler) reserve(index int, q *queue, now time.Time) *group {
	cap := min(q.items.Len(), s.cfg.MaxItems)
	size := s.budgetedSize(q, now, cap)
	batch := &group{
		key:      s.cfg.Keys[index],
		dispatch: Dispatch{Reason: q.reason, Items: size, BudgetLimited: size < cap},
	}
	for range size {
		request := q.items.Front().Value.(*pending)
		s.remove(index, q, request)
		batch.requests = append(batch.requests, request)
		formation := max(0, q.readyAt.Sub(request.queuedAt))
		batch.dispatch.FormationWait = append(batch.dispatch.FormationWait, formation)
		batch.dispatch.CapacityWait = append(batch.dispatch.CapacityWait, now.Sub(request.queuedAt)-formation)
	}
	q.readyAt, q.reason = time.Time{}, ""
	s.cursor = (index + 1) % len(s.cfg.Keys)
	s.active++
	s.activeItems[batch.key] += size
	return batch
}

// budgetedSize keeps the largest FIFO prefix whose estimated completion fits
// both the callers' deadlines and the soft end-to-end target. A single item
// remains eligible even when the estimate is pessimistic.
func (s *Scheduler) budgetedSize(q *queue, now time.Time, cap int) int {
	if s.cfg.ItemEstimate == 0 {
		return cap
	}
	size := 0
	var budget time.Time
	for entry := q.items.Front(); entry != nil && size < cap; entry = entry.Next() {
		request := entry.Value.(*pending)
		budget = firstTime(budget, firstTime(completeBy(request, s.cfg.DeadlineReserve),
			request.queuedAt.Add(s.cfg.LatencyTarget)))
		if size > 0 && now.Add(time.Duration(size+1)*s.cfg.ItemEstimate).After(budget) {
			break
		}
		size++
	}
	return size
}
