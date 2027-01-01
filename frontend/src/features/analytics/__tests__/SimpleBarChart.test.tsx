import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { SimpleBarChart } from '../SimpleBarChart';

describe('SimpleBarChart', () => {
  const sampleData = [
    { label: 'Dec 1', fullLabel: 'Dec 1', value: 30 },
    { label: 'Dec 2', fullLabel: 'Dec 2', value: 60 },
    { label: 'Dec 3', fullLabel: 'Dec 3', value: 45 },
  ];

  it('renders accessible chart label, bars, and axis labels', () => {
    render(
      <SimpleBarChart
        data={sampleData}
        barColor="var(--accent)"
        valueSuffix="m"
        ariaLabel="Daily study minutes"
      />,
    );

    expect(screen.getByRole('img', { name: 'Daily study minutes' })).toBeInTheDocument();
    expect(screen.getByRole('graphics-symbol', { name: 'Dec 1: 30m' })).toBeInTheDocument();
    expect(screen.getByRole('graphics-symbol', { name: 'Dec 2: 60m' })).toBeInTheDocument();
    expect(screen.getByRole('graphics-symbol', { name: 'Dec 3: 45m' })).toBeInTheDocument();
    expect(screen.getByText('Dec 1')).toBeInTheDocument();
    expect(screen.getByText('Dec 2')).toBeInTheDocument();
  });

  it('shows interactive tooltip on hover and keyboard focus', () => {
    render(
      <SimpleBarChart
        data={sampleData}
        barColor="var(--done)"
        yDomainMax={100}
        valueSuffix="%"
        ariaLabel="Quiz scores"
      />,
    );

    const bar = screen.getByRole('graphics-symbol', { name: 'Dec 2: 60%' });
    fireEvent.mouseEnter(bar);
    expect(screen.getByRole('tooltip')).toHaveTextContent('Dec 2');
    expect(screen.getByRole('tooltip')).toHaveTextContent('60%');

    fireEvent.blur(bar);
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();

    fireEvent.focus(bar);
    expect(screen.getByRole('tooltip')).toHaveTextContent('60%');
  });

  it('renders empty message when no data is provided', () => {
    render(
      <SimpleBarChart
        data={[]}
        barColor="var(--accent)"
        ariaLabel="Empty chart"
      />,
    );
    expect(screen.getByText('No data to display.')).toBeInTheDocument();
  });
});
