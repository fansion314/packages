# Invoked by arch/test-install.sh after installing python-pptx.
python - <<'PY'
from pptx import Presentation
import io
presentation = Presentation()
presentation.slides.add_slide(presentation.slide_layouts[6])
stream = io.BytesIO()
presentation.save(stream)
stream.seek(0)
assert len(Presentation(stream).slides) == 1
PY
