package dev.chimera.lab.keyboard;

import android.content.res.Configuration;
import android.graphics.Color;
import android.inputmethodservice.InputMethodService;
import android.view.View;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputConnection;
import android.widget.Button;
import android.widget.LinearLayout;

/**
 * An opt-in, offline Android test fixture for disposable emulators.
 * Produces only fixed test strings for the test WebView. No text is read
 * from the editor, saved to disk or sent to a service.
 */
public final class FixedInput extends InputMethodService {
    private static final String TEST_APP = "dev.chimera.lab.webview";

    private boolean inLab() {
        EditorInfo target = getCurrentInputEditorInfo();
        return target != null && TEST_APP.equals(target.packageName);
    }

    @Override
    public boolean onEvaluateFullscreenMode() {
        return false;
    }

    @Override
    public boolean onEvaluateInputViewShown() {
        return inLab();
    }

    @Override
    public void onStartInputView(EditorInfo info, boolean restarting) {
        super.onStartInputView(info, restarting);
        if (!inLab()) requestHideSelf(0);
    }

    @Override
    public View onCreateInputView() {
        boolean wide = getResources().getConfiguration().orientation
                == Configuration.ORIENTATION_LANDSCAPE;
        int height = Math.round((wide ? 165 : 295) * getResources().getDisplayMetrics().density);
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setBackgroundColor(Color.rgb(20, 28, 36));
        String[] names = {"Tie", "Tiếng", "Gửi", "!", "Xóa"};
        for (int index = 0; index < names.length; index++) {
            final int action = index;
            Button button = new Button(this);
            button.setAllCaps(false);
            button.setText(names[index]);
            button.setOnClickListener(view -> typeSample(action));
            row.addView(button, new LinearLayout.LayoutParams(0, height, 1f));
        }
        return row;
    }

    private void typeSample(int action) {
        if (!inLab() || !isInputViewShown()) return;
        InputConnection input = getCurrentInputConnection();
        if (input == null) return;
        switch (action) {
            case 0:
                input.setComposingText("Tie", 1);
                break;
            case 1:
                input.setComposingText("Tie\u0302\u0301ng", 1);
                break;
            case 2:
                input.commitText("Tie\u0302\u0301ng Vie\u0323\u0302t", 1);
                break;
            case 3:
                input.commitText("!", 1);
                break;
            case 4:
                input.deleteSurroundingText(1, 0);
                break;
        }
    }
}
