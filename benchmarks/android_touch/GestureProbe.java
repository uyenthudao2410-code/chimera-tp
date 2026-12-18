package dev.chimera.lab.webview;

import android.content.Intent;
import android.os.SystemClock;
import android.view.InputDevice;
import android.view.MotionEvent;
import android.webkit.WebView;

/**
 * Reproducible contacts in our own foreground WebView. Events never leave
 * this view. No instrumentation service, JavaScript bridge or device input
 * permission is needed. Each trajectory is fixed and uses the display clock.
 */
final class GestureProbe implements Runnable {
    private static final long DRAG_MS = 320;
    private static final long HOLD_MS = 135;
    private final WebView target;
    private final Kind kind;
    private final int cx;
    private final int cy;
    private final float unit;
    private final int[] contacts = {7, 11, 3};
    private final int count;
    private long down;
    private int active;
    private boolean finished;

    private enum Kind {
        SCROLL_TWO, SCROLL_THREE, CANCEL_TWO, SPREAD, PINCH, DRAG
    }

    private GestureProbe(WebView target, Kind kind, int x, int y) {
        this.target = target;
        this.kind = kind;
        this.cx = x;
        this.cy = y;
        this.unit = target.getResources().getDisplayMetrics().density;
        this.count = kind == Kind.SCROLL_THREE ? 3 : kind == Kind.DRAG ? 1 : 2;
    }

    static GestureProbe start(WebView view, Intent request) {
        Kind kind;
        try {
            kind = Kind.valueOf(request.getStringExtra("gesture"));
        } catch (IllegalArgumentException | NullPointerException e) {
            return null;
        }
        int x = request.getIntExtra("cx", -1);
        int y = request.getIntExtra("cy", -1);
        int edge = Math.round(82 * view.getResources().getDisplayMetrics().density);
        if (x < edge || y < edge || x >= view.getWidth() - edge || y >= view.getHeight() - edge) {
            return null;
        }
        GestureProbe probe = new GestureProbe(view, kind, x, y);
        // Let the activity regain focus after delivery of the singleTask intent.
        view.postDelayed(probe, 95);
        return probe;
    }

    boolean busy() {
        return !finished;
    }

    void stop() {
        if (finished) return;
        target.removeCallbacks(this);
        if (active > 0 && target.isAttachedToWindow()) {
            emit(MotionEvent.ACTION_CANCEL, 1, 0);
        }
        active = 0;
        finished = true;
    }

    private void emit(int action, float part, float pan) {
        MotionEvent.PointerProperties[] ids = new MotionEvent.PointerProperties[active];
        MotionEvent.PointerCoords[] positions = new MotionEvent.PointerCoords[active];
        float radius = 36;
        if (kind == Kind.SPREAD) radius = 32 + 32 * part;
        if (kind == Kind.PINCH) radius = 64 - 34 * part;
        for (int i = 0; i < active; i++) {
            MotionEvent.PointerProperties id = new MotionEvent.PointerProperties();
            id.id = contacts[i];
            id.toolType = MotionEvent.TOOL_TYPE_FINGER;
            ids[i] = id;
            MotionEvent.PointerCoords pos = new MotionEvent.PointerCoords();
            float dx = (id.id == 7 ? -radius : id.id == 11 ? radius : 0) - pan;
            float dy = 0;
            if (kind == Kind.SCROLL_THREE) dy = -32 + 64 * part;
            if (kind == Kind.SCROLL_TWO || kind == Kind.CANCEL_TWO) dy = 32 - 64 * part;
            if (kind == Kind.DRAG) dx = -32 + 64 * part;
            pos.x = cx + dx * unit;
            pos.y = cy + dy * unit;
            pos.pressure = 1;
            pos.size = .12f;
            positions[i] = pos;
        }
        MotionEvent event = MotionEvent.obtain(
                down, SystemClock.uptimeMillis(), action, active, ids, positions,
                0, 0, 1, 1, 0, 0, InputDevice.SOURCE_TOUCHSCREEN, 0);
        try {
            target.dispatchTouchEvent(event);
        } finally {
            event.recycle();
        }
    }

    private void liftFirst() {
        // Remove index 0. The surviving pointers change index but keep IDs.
        emit(MotionEvent.ACTION_POINTER_UP, 1, 0);
        active--;
        System.arraycopy(contacts, 1, contacts, 0, active);
    }

    @Override
    public void run() {
        if (finished) return;
        if (!target.hasWindowFocus() || !target.isShown() || !target.isAttachedToWindow()) {
            stop();
            return;
        }
        if (down == 0) {
            down = SystemClock.uptimeMillis();
            active = 1;
            emit(MotionEvent.ACTION_DOWN, 0, 0);
        } else if (active < count && SystemClock.uptimeMillis() - down < DRAG_MS) {
            int action = MotionEvent.ACTION_POINTER_DOWN
                    | (active << MotionEvent.ACTION_POINTER_INDEX_SHIFT);
            active++;
            emit(action, 0, 0);
        } else {
            long elapsed = SystemClock.uptimeMillis() - down;
            if (elapsed < DRAG_MS + 60) {
                float part = Math.max(0, Math.min(1, (elapsed - 60f) / DRAG_MS));
                emit(MotionEvent.ACTION_MOVE, part, 0);
            } else if (elapsed < DRAG_MS + 60 + HOLD_MS) {
                if (kind == Kind.CANCEL_TWO) {
                    stop();
                    return;
                }
                emit(MotionEvent.ACTION_MOVE, 1, 0);
            } else if (active > 1) {
                liftFirst();
            } else {
                long afterLift = elapsed - DRAG_MS - 60 - HOLD_MS;
                // Pinch, lift the first finger, then pan with the second.
                if (kind == Kind.SPREAD && afterLift < 360) {
                    emit(MotionEvent.ACTION_MOVE, 1, 32 * Math.min(1, afterLift / 180f));
                } else {
                    emit(MotionEvent.ACTION_UP, 1, kind == Kind.SPREAD ? 32 : 0);
                    active = 0;
                    finished = true;
                    return;
                }
            }
        }
        target.postOnAnimation(this);
    }
}
