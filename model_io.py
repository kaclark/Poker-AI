"""Portable trained NEAT networks: JSON weights, never browser-side pickle."""

import neat
from neat.activations import ActivationFunctionSet
from neat.aggregations import AggregationFunctionSet

from poker import FEATURE_NAMES

ACTIONS = ("fold", "call", "raise")


def export_network(network):
    """Serialize the evaluated feed-forward graph, including evolved hidden nodes."""
    activations = ActivationFunctionSet().functions
    aggregations = AggregationFunctionSet().functions

    def name_for(function, definitions):
        for name, candidate in definitions.items():
            if function is candidate:
                return name
        raise ValueError(f"Cannot export custom NEAT function {function!r}.")

    return {"format": 1, "features": list(FEATURE_NAMES), "actions": list(ACTIONS),
            "inputs": network.input_nodes, "outputs": network.output_nodes,
            "nodes": [{"id": node, "activation": name_for(activation, activations),
                       "aggregation": name_for(aggregation, aggregations),
                       "bias": bias, "response": response, "links": links}
                      for node, activation, aggregation, bias, response, links in network.node_evals]}


def load_export(data):
    """Reconstruct the real neat-python inference network from a build artifact."""
    if (data.get("format") != 1 or data.get("features") != list(FEATURE_NAMES)
            or data.get("actions") != list(ACTIONS)
            or len(data.get("inputs", [])) != 12 or len(data.get("outputs", [])) != 3):
        raise ValueError("Model does not match the poker observation/action format.")
    activations = ActivationFunctionSet()
    aggregations = AggregationFunctionSet()
    nodes = [(node["id"], activations.get(node["activation"]),
              aggregations.get(node["aggregation"]), node["bias"], node["response"],
              node["links"]) for node in data["nodes"]]
    return neat.nn.FeedForwardNetwork(data["inputs"], data["outputs"], nodes)


def network_policy(network):
    def decide(features, legal):
        scores = network.activate(features)
        return max(legal, key=lambda action: scores[ACTIONS.index(action)])
    return decide
