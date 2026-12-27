// Why a wizard field cannot be used, under the field. The field points here with
// aria-describedby={id} and says aria-invalid.
export function FieldProblem({ id, problem }) {
  if (!problem) return null;
  return <div id={id} className="error-message" role="alert">{problem}</div>;
}
