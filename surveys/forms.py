from django import forms

from .models import Answer, Question


class ResponseForm(forms.Form):
    flow = forms.CharField(widget=forms.HiddenInput, max_length=40)

    def __init__(self, questions, flow, submission=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["flow"].initial = flow
        previous = {}
        if submission is not None:
            previous = {answer.question_id: answer for answer in submission.answers.prefetch_related("options")}
        for question in questions:
            choices = [(str(option.pk), option.label) for option in question.options.all()]
            key = f"question_{question.pk}"
            common = {"label": question.label, "required": question.required}
            if question.kind == Question.Kind.TEXT:
                field = forms.CharField(max_length=2000, widget=forms.Textarea(
                    attrs={"rows": 5, "aria-labelledby": f"{key}_label"},
                ), **common)
            elif question.kind == Question.Kind.SINGLE:
                field = forms.ChoiceField(choices=choices, widget=forms.RadioSelect, **common)
            else:
                field = forms.MultipleChoiceField(choices=choices, widget=forms.CheckboxSelectMultiple, **common)
            if answer := previous.get(question.pk):
                options = [str(option.pk) for option in answer.options.all()]
                if question.kind == Question.Kind.TEXT:
                    field.initial = answer.text
                elif question.kind == Question.Kind.SINGLE:
                    field.initial = options[0] if options else None
                else:
                    field.initial = options
            self.fields[key] = field

    def write_answers(self, submission, questions):
        submission.answers.all().delete()
        for question in questions:
            value = self.cleaned_data[f"question_{question.pk}"]
            if value:
                text = value if question.kind == Question.Kind.TEXT else ""
                answer = Answer.objects.create(submission=submission, question=question, text=text)
                if question.kind == Question.Kind.SINGLE:
                    answer.options.add(int(value))
                elif question.kind == Question.Kind.MULTIPLE:
                    answer.options.add(*(int(option) for option in value))
