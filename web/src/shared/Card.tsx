// A titled container, as consoles lay out settings: heading and description on the left,
// what you can do with its contents on the right.
export function Card({ title, description, actions, children }: {
	title: string; description?: React.ReactNode; actions?: React.ReactNode; children?: React.ReactNode;
}) {
	return (
		<section className="card">
			<header className="card-head">
				<div>
					<h2>{title}</h2>
					{description && <p>{description}</p>}
				</div>
				{actions && <div className="card-actions">{actions}</div>}
			</header>
			{children && <div className="card-body">{children}</div>}
		</section>
	);
}
